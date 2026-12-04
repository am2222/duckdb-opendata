#define DUCKDB_EXTENSION_MAIN

#include "opendata_extension.hpp"
#include "opendata_macros.hpp"

#include "duckdb.hpp"
#include "duckdb/catalog/catalog.hpp"
#include "duckdb/catalog/catalog_entry/schema_catalog_entry.hpp"
#include "duckdb/catalog/catalog_transaction.hpp"
#include "duckdb/common/exception.hpp"
#include "duckdb/common/types/geometry.hpp"
#include "duckdb/common/vector_operations/unary_executor.hpp"
#include "duckdb/common/vector/vector_iterator.hpp"
#include "duckdb/common/vector/vector_writer.hpp"
#include "duckdb/function/scalar_function.hpp"
#include "duckdb/function/table_function.hpp"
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

// opendata_http_get(url[, headers MAP(VARCHAR, VARCHAR)]) -> STRUCT(status INTEGER, reason VARCHAR, body VARCHAR)
// opendata_http(method, url, headers, body) -> the same, for GET or POST
//
// headers are added to the request, e.g. a recipe's API key; an HTTP secret scoped to the URL applies as well.
// Requests go through DuckDB's own HTTP stack (httpfs): its settings (http_retries, http_timeout, proxy, ...),
// HTTP secrets and allowed_directories apply. They never throw for an HTTP failure: a failed request comes
// back as status -1 with the error as reason, so the recipe macros decide what an error is.
//
// The recipe macros only call what this file provides, so new and changed recipes load into a released extension
// with opendata_update() (see OPENDATA_RUNTIME).

// What recipe SQL may call. 1: opendata_http_get(url). 2: opendata_http_get(url, headers) and opendata_http(...).
// 3: opendata_bbox(geometry).
// Raise it when recipe SQL needs something new from C++; the published recipe files are built per runtime, so an
// older extension keeps receiving every recipe it can run.
static constexpr int32_t OPENDATA_RUNTIME = 3;
// Marks the macros opendata created: opendata_load replaces only these, never a function of DuckDB or another extension
static constexpr const char *OPENDATA_MARK = "opendata recipe";
static constexpr const char *DEFAULT_RECIPES_URL = "https://am2222.github.io/duckdb-opendata/recipes/";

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

using HeaderList = vector<std::pair<string, string>>;

static HttpResult HttpRequestOnce(DatabaseInstance &db, HTTPTransportManager::Session &session, const string &method,
                                  const string &url, const HeaderList &extra_headers, const string *body,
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
	for (auto &header : extra_headers) {
		headers.Insert(header.first, header.second);
	}
	unique_ptr<HTTPResponse> response;
	string post_body; // a POST's body, when the client hands it over separately
	if (method == "POST") {
		auto data = body ? const_data_ptr_cast(body->data()) : nullptr;
		PostRequestInfo request(url, headers, params, data, body ? body->size() : 0);
		request.try_request = true;
		request.retry_budget = budget;
		response = session.Request(request);
		post_body = std::move(request.buffer_out);
	} else {
		GetRequestInfo request(url, headers, params, response_handler, content_handler);
		request.try_request = true;    // return failed responses instead of throwing
		request.retry_budget = budget; // transport and status retries share the operation's budget
		response = session.Request(request);
	}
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
	if (result.body.empty()) {
		result.body = !response->body.empty() ? response->body : post_body;
	}
	return result;
}

static HttpResult HttpRequest(ClientContext &context, const string &method, const string &url,
                              const HeaderList &extra_headers, const string *body = nullptr) {
	if (method != "GET" && method != "POST") {
		throw InvalidInputException("opendata_http: method must be GET or POST, not '%s'", method);
	}
	if (method == "GET" && body) {
		throw InvalidInputException("opendata_http: a GET request has no body");
	}
	auto &db = DatabaseInstance::GetDatabase(context);
	auto &manager = db.config.GetHTTPTransportManager();
	auto session = manager.CreateSession(context, url);

	// A secret's headers (EXTRA_HTTP_HEADERS, BEARER_TOKEN) are in the session's parameters. DuckDB 2.0.1 sends
	// them twice on this path: BaseRequest merges them into the request's headers and the client adds them again,
	// so `Authorization: Basic x` arrives as "Basic x,Basic x". Send them once, as request headers. The recipe's
	// own headers come first: HTTPHeaders::Insert keeps the first value, so an argument overrides a secret.
	auto &params = session.Parameters();
	HeaderList headers = extra_headers;
	for (auto &header : params.extra_headers) {
		headers.emplace_back(header.first, header.second);
	}
	params.extra_headers.clear();

	// This loop is the operation's coordinator: core retries transport failures and statuses, and the body decides
	// the rest. An error document that asks to come back later is retried like its status, with DuckDB's back-off,
	// http_retries and the host's retry quota.
	HTTPRetryBudget budget(params, HTTPRetryOutcomeOwner::COORDINATOR);
	HttpResult result;
	budget.Run([&]() {
		result = HttpRequestOnce(db, session, method, url, headers, body, budget);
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

static HeaderList ReadHeaders(Vector &vector, idx_t row) {
	// one request per row, so reading the (small) header map as a Value costs nothing next to it
	HeaderList headers;
	auto map = vector.GetValue(row);
	if (map.IsNull()) {
		return headers;
	}
	for (auto &pair : MapValue::GetChildren(map)) {
		auto &kv = StructValue::GetChildren(pair);
		if (!kv[0].IsNull() && !kv[1].IsNull()) {
			headers.emplace_back(kv[0].ToString(), kv[1].ToString());
		}
	}
	return headers;
}

template <class WRITER>
static void WriteResult(WRITER &writer, const HttpResult &response) {
	writer.WriteValue([&](auto &status_writer, auto &reason_writer, auto &body_writer) {
		status_writer.WriteValue(response.status);
		reason_writer.WriteValue(string_t(response.reason));
		body_writer.WriteValue(string_t(response.body));
	});
}

static void OpendataHttpFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto &context = state.GetContext();
	ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
	auto count = args.size();
	auto writer = FlatVector::Writer<VectorStructType<int32_t, string_t, string_t>>(result, count);
	for (idx_t row = 0; row < count; row++) {
		auto method = args.data[0].GetValue(row);
		auto url = args.data[1].GetValue(row);
		if (method.IsNull() || url.IsNull()) {
			writer.WriteNull();
			continue;
		}
		auto body_value = args.data[3].GetValue(row);
		string body = body_value.IsNull() ? string() : body_value.ToString();
		auto response = HttpRequest(context, StringUtil::Upper(method.ToString()), url.ToString(),
		                            ReadHeaders(args.data[2], row), body_value.IsNull() ? nullptr : &body);
		WriteResult(writer, response);
	}
}

static void OpendataHttpGetFunction(DataChunk &args, ExpressionState &state, Vector &result) {
	auto &context = state.GetContext();
	// https needs httpfs: DuckDB's core HTTP client only speaks plain http
	ExtensionHelper::TryAutoLoadExtension(context, "httpfs");

	auto count = args.size();
	auto urls = args.data[0].Values<string_t>();
	auto writer = FlatVector::Writer<VectorStructType<int32_t, string_t, string_t>>(result, count);
	idx_t row = 0;
	for (auto entry : urls) {
		auto row_index = row++;
		if (!entry.IsValid()) {
			writer.WriteNull();
			continue;
		}
		auto headers = args.ColumnCount() > 1 ? ReadHeaders(args.data[1], row_index) : HeaderList();
		WriteResult(writer, HttpRequest(context, "GET", entry.GetValue().GetString(), headers));
	}
}

// Recipe SQL, from the embedded header or a downloaded file: every statement must be a CREATE MACRO
static vector<unique_ptr<CreateMacroInfo>> ParseRecipeMacros(const string &sql, const string &origin) {
	auto parser = Parser::GetBuiltinParser();
	parser.ParseQuery(sql);
	vector<unique_ptr<CreateMacroInfo>> macros;
	for (auto &statement : parser.statements) {
		if (statement->type != StatementType::CREATE_STATEMENT) {
			throw InvalidInputException("opendata: %s holds a statement that is not CREATE MACRO", origin);
		}
		auto &create = statement->Cast<CreateStatement>();
		if (create.info->type != CatalogType::MACRO_ENTRY && create.info->type != CatalogType::TABLE_MACRO_ENTRY) {
			throw InvalidInputException("opendata: %s holds a statement that is not CREATE MACRO", origin);
		}
		auto info = unique_ptr_cast<CreateInfo, CreateMacroInfo>(std::move(create.info));
		// parsed names carry no schema; the loader moves DEFAULT_SCHEMA macros into the extension's schema
		info->SetQualifiedName(QualifiedName({Identifier(DEFAULT_SCHEMA)}, info->GetQualifiedName().Name()));
		info->temporary = true;
		info->internal = true;
		info->comment = Value(OPENDATA_MARK);
		macros.push_back(std::move(info));
	}
	return macros;
}

// The recipe macros, compiled from recipes/ by `opendata build --backend extension` into opendata_macros.hpp
static void RegisterRecipeMacros(ExtensionLoader &loader) {
	for (idx_t i = 0; OPENDATA_MACROS[i] != nullptr; i++) {
		for (auto &info : ParseRecipeMacros(OPENDATA_MACROS[i], "the embedded recipes")) {
			info->on_conflict = OnCreateConflict::ERROR_ON_CONFLICT;
			loader.RegisterFunction(*info);
		}
	}
}

// ---------------------------------------------------------------- opendata_load / opendata_update
//
// Download a recipe file (`opendata build` output for this runtime) and replace the recipe macros with it.

struct LoadData : public TableFunctionData {
	string url;
	int32_t runtime = 0;
	int64_t macros = 0;
};

struct LoadState : public GlobalTableFunctionState {
	bool done = false;
};

static string RecipesUrl(ClientContext &context) {
	Value value;
	string base = DEFAULT_RECIPES_URL;
	if (context.TryGetCurrentSetting(Identifier("opendata_recipes_url"), value) && !value.IsNull()) {
		base = value.ToString();
	}
	if (!StringUtil::EndsWith(base, "/")) {
		base += "/";
	}
	return base + "recipes-r" + std::to_string(OPENDATA_RUNTIME) + ".sql";
}

static unique_ptr<FunctionData> LoadRecipes(ClientContext &context, const string &url, vector<LogicalType> &types,
                                            vector<Identifier> &names) {
	ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
	auto response = HttpRequest(context, "GET", url, HeaderList());
	if (response.status != 200) {
		throw IOException("opendata: could not download %s: %s %s", url,
		                  response.status < 0 ? "" : std::to_string(response.status), response.reason);
	}
	// the file names the runtime its macros need; a newer one means this extension is too old for them
	duckdb_re2::RE2 runtime_pattern("--\\s*opendata-runtime:\\s*(\\d+)");
	string runtime_text;
	if (!duckdb_re2::RE2::PartialMatch(response.body.substr(0, 4096), runtime_pattern, &runtime_text)) {
		throw InvalidInputException("opendata: %s is not an opendata recipe file (no `-- opendata-runtime:` line)",
		                            url);
	}
	auto runtime = std::stoi(runtime_text);
	if (runtime > OPENDATA_RUNTIME) {
		throw InvalidInputException("opendata: %s needs opendata runtime %d, and this extension has %d: update it with "
		                            "UPDATE EXTENSIONS (opendata)",
		                            url, runtime, OPENDATA_RUNTIME);
	}
	auto macros = ParseRecipeMacros(response.body, url);

	auto &db = DatabaseInstance::GetDatabase(context);
	auto &catalog = Catalog::GetSystemCatalog(db);
	auto transaction = CatalogTransaction::GetSystemTransaction(db);
	auto &schema = catalog.GetSchema(transaction, Identifier(DEFAULT_SCHEMA));
	// check every name before replacing any: a file may only replace opendata's own macros, or add new names
	for (auto &info : macros) {
		auto &name = info->GetQualifiedName().Name();
		for (auto type : {CatalogType::TABLE_MACRO_ENTRY, CatalogType::MACRO_ENTRY, CatalogType::TABLE_FUNCTION_ENTRY,
		                  CatalogType::SCALAR_FUNCTION_ENTRY, CatalogType::AGGREGATE_FUNCTION_ENTRY}) {
			auto existing = schema.GetEntry(transaction, type, name);
			if (existing && (existing->comment.IsNull() || existing->comment.ToString() != OPENDATA_MARK)) {
				throw InvalidInputException(
				    "opendata: %s defines %s, which is not an opendata function: nothing was loaded", url,
				    name.GetIdentifierName());
			}
		}
	}
	for (auto &info : macros) {
		info->on_conflict = OnCreateConflict::REPLACE_ON_CONFLICT;
		info->extension_name = Identifier("opendata");
		catalog.CreateFunction(transaction, *info);
	}

	auto data = make_uniq<LoadData>();
	data->url = url;
	data->runtime = runtime;
	data->macros = NumericCast<int64_t>(macros.size());
	types = {LogicalType::VARCHAR, LogicalType::INTEGER, LogicalType::BIGINT};
	names = {Identifier("url"), Identifier("runtime"), Identifier("macros")};
	return std::move(data);
}

static unique_ptr<FunctionData> LoadBind(ClientContext &context, TableFunctionBindInput &input,
                                         vector<LogicalType> &types, vector<Identifier> &names) {
	if (input.inputs[0].IsNull()) {
		throw InvalidInputException("opendata_load: the URL is NULL");
	}
	return LoadRecipes(context, input.inputs[0].ToString(), types, names);
}

static unique_ptr<FunctionData> UpdateBind(ClientContext &context, TableFunctionBindInput &input,
                                           vector<LogicalType> &types, vector<Identifier> &names) {
	return LoadRecipes(context, RecipesUrl(context), types, names);
}

static unique_ptr<GlobalTableFunctionState> LoadInit(ClientContext &, TableFunctionInitInput &) {
	return make_uniq<LoadState>();
}

static void LoadFunction(ClientContext &, TableFunctionInput &input, DataChunk &output) {
	auto &state = input.global_state->Cast<LoadState>();
	if (state.done) {
		return;
	}
	auto &data = input.bind_data->Cast<LoadData>();
	output.data[0].Append(Value(data.url));
	output.data[1].Append(Value::INTEGER(data.runtime));
	output.data[2].Append(Value::BIGINT(data.macros));
	output.CheckCardinality(1);
	state.done = true;
}

static void RuntimeFunction(DataChunk &args, ExpressionState &, Vector &result) {
	result.Reference(Value::INTEGER(OPENDATA_RUNTIME), count_t(args.size()));
}

// opendata_bbox(geometry) -> 'west,south,east,north': the bounding box a recipe's bbox argument sends, so a
// GEOMETRY can be passed where a bbox is asked for. Reads the extent from the WKB (no spatial extension needed);
// Z and M are ignored. The recipe macros check the CRS first: the coordinates are sent as they are.
static void BboxFunction(DataChunk &args, ExpressionState &, Vector &result) {
	UnaryExecutor::Execute<string_t, string_t>(args.data[0], result, args.size(), [&](const string_t &wkb) {
		auto extent = GeometryExtent::Empty();
		if (Geometry::GetExtent(wkb, extent) == 0 || !extent.HasX() || !extent.HasY()) {
			throw InvalidInputException("opendata: the bbox geometry is empty");
		}
		auto text = Value::DOUBLE(extent.x_min).ToString() + "," + Value::DOUBLE(extent.y_min).ToString() + "," +
		            Value::DOUBLE(extent.x_max).ToString() + "," + Value::DOUBLE(extent.y_max).ToString();
		return StringVector::AddString(result, text);
	});
}

static void LoadInternal(ExtensionLoader &loader) {
	ScalarFunctionSet http_get("opendata_http_get");
	ScalarFunction plain({LogicalType::VARCHAR}, HttpResultType(), OpendataHttpGetFunction);
	ScalarFunction with_headers({LogicalType::VARCHAR, LogicalType::MAP(LogicalType::VARCHAR, LogicalType::VARCHAR)},
	                            HttpResultType(), OpendataHttpGetFunction);
	// every call is a request: never fold, cache or deduplicate it
	plain.SetVolatile();
	with_headers.SetVolatile();
	http_get.AddFunction(plain);
	http_get.AddFunction(with_headers);
	loader.RegisterFunction(http_get);

	ScalarFunction http("opendata_http",
	                    {LogicalType::VARCHAR, LogicalType::VARCHAR,
	                     LogicalType::MAP(LogicalType::VARCHAR, LogicalType::VARCHAR), LogicalType::VARCHAR},
	                    HttpResultType(), OpendataHttpFunction);
	http.SetVolatile();
	http.SetNullHandling(FunctionNullHandling::SPECIAL_HANDLING); // a NULL body or header map is no body or headers
	loader.RegisterFunction(http);

	ScalarFunction bbox("opendata_bbox", {LogicalType::GEOMETRY()}, LogicalType::VARCHAR, BboxFunction);
	bbox.SetFallible(); // an empty geometry is an error
	loader.RegisterFunction(bbox);
	loader.RegisterFunction(ScalarFunction("opendata_runtime", {}, LogicalType::INTEGER, RuntimeFunction));
	TableFunction load("opendata_load", {LogicalType::VARCHAR}, LoadFunction, LoadBind, LoadInit);
	loader.RegisterFunction(load);
	TableFunction update("opendata_update", {}, LoadFunction, UpdateBind, LoadInit);
	loader.RegisterFunction(update);

	auto &config = DBConfig::GetConfig(loader.GetDatabaseInstance());
	config.AddExtensionOption(
	    Identifier("opendata_recipes_url"),
	    "Where opendata_update() downloads recipes: a URL ending in /, holding recipes-r<runtime>.sql",
	    LogicalType::VARCHAR, Value(DEFAULT_RECIPES_URL));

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
