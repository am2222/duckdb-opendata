#define DUCKDB_EXTENSION_MAIN

#include "opendata_extension.hpp"
#include "opendata_macros.hpp"

#include "duckdb.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/common/vector/vector_iterator.hpp"
#include "duckdb/common/vector/vector_writer.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/main/database.hpp"
#include "duckdb/main/extension/extension_loader.hpp"
#include "duckdb/main/extension_helper.hpp"
#include "duckdb/main/http/http_transport_manager.hpp"
#include "duckdb/main/http/http_retry_budget.hpp"
#include "duckdb/main/http/http_util.hpp"
#include "re2/re2.h"
#include "duckdb/parser/parsed_data/create_macro_info.hpp"
#include "duckdb/parser/parser.hpp"
#include "duckdb/parser/statement/create_statement.hpp"

namespace duckdb {

// opendata_http_get(url) -> STRUCT(status INTEGER, reason VARCHAR, body VARCHAR)
//
// A GET through DuckDB's own HTTP stack (httpfs): its settings (http_retries, http_timeout, proxy, ...),
// HTTP secrets and allowed_directories apply. It never throws for an HTTP failure: a failed request comes
// back as status -1 with the error as reason, so the recipe macros decide what an error is.

static LogicalType HttpResultType() {
	child_list_t<LogicalType> children;
	children.emplace_back("status", LogicalType::INTEGER);
	children.emplace_back("reason", LogicalType::VARCHAR);
	children.emplace_back("body", LogicalType::VARCHAR);
	return LogicalType::STRUCT(std::move(children));
}

struct HttpResult {
	int32_t status = -1;
	string reason;
	string body;
};

// The status an error document behind HTTP 200 names, e.g. ArcGIS's {"error": {"code": 429, ...}}; 0 if none.
static int32_t ErrorDocumentCode(const string &body) {
	auto start = body.find_first_not_of(" \t\r\n");
	if (start == string::npos || body.compare(start, 1, "{") != 0) {
		return 0;
	}
	auto error = body.find("\"error\"", start);
	if (error == string::npos || error > start + 16) {
		return 0;
	}
	duckdb_re2::RE2 code_pattern("\"code\"\\s*:\\s*(\\d{3})");
	string code;
	if (!duckdb_re2::RE2::PartialMatch(body.substr(error, 512), code_pattern, &code)) {
		return 0;
	}
	return std::stoi(code);
}

static HttpResult HttpGetOnce(DatabaseInstance &db, HTTPTransportManager::Session &session, const string &url,
                              HTTPRetryBudget &budget) {
	auto &params = session.Parameters();
	HttpResult result;
	auto response_handler = [&](const HTTPResponse &) {
		result.body.clear(); // a redirect or a retry starts the body afresh
		return true;
	};
	auto content_handler = [&](const_data_ptr_t data, idx_t length) {
		result.body.append(const_char_ptr_cast(data), length);
		return true;
	};
	HTTPHeaders headers(db);
	GetRequestInfo request(url, headers, params, response_handler, content_handler);
	request.try_request = true;    // return failed responses instead of throwing
	request.retry_budget = budget; // transport and status retries share the operation's budget
	auto response = session.Request(request);
	if (!response) {
		result.reason = "no response";
		return result;
	}
	if (response->HasRequestError()) {
		result.status = -1;
		result.reason = response->GetRequestError();
		return result;
	}
	result.status = static_cast<int32_t>(response->status);
	result.reason = response->reason;
	if (result.body.empty() && !response->body.empty()) {
		result.body = response->body;
	}
	return result;
}

static HttpResult HttpGet(ClientContext &context, const string &url) {
	auto &db = DatabaseInstance::GetDatabase(context);
	auto &manager = db.config.GetHTTPTransportManager();
	auto session = manager.CreateSession(context, url);

	// This loop is the operation's coordinator: core retries transport failures and statuses, and the body decides
	// the rest. An error document that asks to come back later is retried like its status, with DuckDB's back-off,
	// http_retries and the host's retry quota.
	HTTPRetryBudget budget(session.Parameters(), HTTPRetryOutcomeOwner::COORDINATOR);
	HttpResult result;
	budget.Run([&]() {
		result = HttpGetOnce(db, session, url, budget);
		if (result.status != 200) {
			return HTTPRetryDecision::Failure();
		}
		auto code = ErrorDocumentCode(result.body);
		if (code == 429 || code == 503) {
			return HTTPRetryDecision::Throttled();
		}
		if (code == 500 || code == 502 || code == 504) {
			return HTTPRetryDecision::Retry();
		}
		return code == 0 ? HTTPRetryDecision::Success() : HTTPRetryDecision::Failure();
	});
	return result;
}

static void OpendataHttpGetFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto &context = state.GetContext();
	// https needs httpfs: DuckDB's core HTTP client only speaks plain http
	ExtensionHelper::TryAutoLoadExtension(context, "httpfs");

	auto count = args.size();
	auto urls = args.data[0].Values<string_t>();
	auto writer = FlatVector::Writer<VectorStructType<int32_t, string_t, string_t>>(result, count);
	for (auto entry : urls) {
		if (!entry.IsValid()) {
			writer.WriteNull();
			continue;
		}
		auto response = HttpGet(context, entry.GetValue().GetString());
		writer.WriteValue([&](auto &status_writer, auto &reason_writer, auto &body_writer) {
			status_writer.WriteValue(response.status);
			reason_writer.WriteValue(string_t(response.reason));
			body_writer.WriteValue(string_t(response.body));
		});
	}
}

// The recipe macros, compiled from recipes/ by `opendata build --backend extension` into opendata_macros.hpp
static void RegisterRecipeMacros(ExtensionLoader &loader) {
	for (idx_t i = 0; OPENDATA_MACROS[i] != nullptr; i++) {
		auto parser = Parser::GetBuiltinParser();
		parser.ParseQuery(OPENDATA_MACROS[i]);
		for (auto &statement : parser.statements) {
			if (statement->type != StatementType::CREATE_STATEMENT) {
				throw InternalException("opendata: embedded recipe SQL is not a CREATE MACRO statement");
			}
			auto &create = statement->Cast<CreateStatement>();
			auto &info = create.info->Cast<CreateMacroInfo>();
			// parsed names carry no schema; the loader moves DEFAULT_SCHEMA macros into the extension's schema
			info.SetQualifiedName(QualifiedName({Identifier(DEFAULT_SCHEMA)}, info.GetQualifiedName().Name()));
			info.temporary = true;
			info.internal = true;
			info.on_conflict = OnCreateConflict::ERROR_ON_CONFLICT;
			loader.RegisterFunction(info);
		}
	}
}

static void LoadInternal(ExtensionLoader &loader) {
	ScalarFunction http_get("opendata_http_get", {LogicalType::VARCHAR}, HttpResultType(), OpendataHttpGetFunction);
	// every call is a request: never fold, cache or deduplicate it
	http_get.SetVolatile();
	loader.RegisterFunction(http_get);

	// the recipe macros parse responses with json functions; autoload, if enabled, saves users a LOAD json
	ExtensionHelper::TryAutoLoadExtension(loader.GetDatabaseInstance(), "json");
	RegisterRecipeMacros(loader);
}

void OpendataExtension::Load(ExtensionLoader &loader) {
	LoadInternal(loader);
}

std::string OpendataExtension::Name() {
	return "opendata";
}

std::string OpendataExtension::Version() const {
#ifdef EXT_VERSION_OPENDATA
	return EXT_VERSION_OPENDATA;
#else
	return "";
#endif
}

} // namespace duckdb

extern "C" {

DUCKDB_CPP_EXTENSION_ENTRY(opendata, loader) {
	duckdb::LoadInternal(loader);
}
}
