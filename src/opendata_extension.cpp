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
#include "duckdb/planner/binder.hpp"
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
#include "duckdb/parser/statement/select_statement.hpp"
#include "duckdb/parser/tableref/subqueryref.hpp"
#include "duckdb/common/json_document.hpp"

#include <algorithm>
#include <deque>
#include <future>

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
// 3: opendata_bbox(geometry). 4: _opendata_pages(...), the only way a recipe fetches since.
// Raise it when recipe SQL needs something new from C++; the published recipe files are built per runtime, so an
// older extension keeps receiving every recipe it can run.
static constexpr int32_t OPENDATA_RUNTIME = 4;
// Marks the macros opendata created: opendata_load replaces only these, never a function of DuckDB or another extension
static constexpr const char *OPENDATA_MARK = "opendata recipe";
static constexpr const char *DEFAULT_RECIPES_URL = "https://am2222.github.io/duckdb-opendata/recipes/";
static constexpr const char *DEFAULT_CATALOG_URL = "https://am2222.github.io/duckdb-opendata/catalog.parquet";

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

// DuckDB-WASM reports a request the browser got no response to (a network error, or one blocked by CORS or a
// content blocker) as HTTP 404 with this reason. It is not the server's 404: retry it like a transport failure, and
// say what it is.
static constexpr const char *WASM_NO_RESPONSE = "might be potentially a CORS error";

static bool NoBrowserResponse(HttpResult &result) {
	if (result.status != 404 || !StringUtil::Contains(result.reason, WASM_NO_RESPONSE)) {
		return false;
	}
	result.status = -1;
	result.reason = "in the browser: the network failed, or CORS or a content blocker stopped the request (the "
	                "browser console says which)";
	return true;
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
		if (NoBrowserResponse(result)) {
			return HTTPRetryDecision::Retry();
		}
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

// ---------------------------------------------------------------- _opendata_pages
//
// _opendata_pages(url, headers, token, by_page, start, send_first, page_size, records, masked, ahead): the pages of an
// API recipe, one row each, in order. It is an in-out function, so the arguments may come from a subquery, a LATERAL
// join or a bound parameter, like the recipe macros' own.
//   token       the query parameter that asks for a page; NULL: the URL is the only page
//   by_page     the token counts pages (PageIncrement); else it counts records (OffsetIncrement)
//   start       the first page's token, sent on the first request only with send_first
//   page_size   a page with fewer records is the last one
//   records     the path of the records in a page, e.g. ['result', 'records']; [] for the whole body
//   masked      query parameters that carry a credential: errors show their value as ***
//   ahead       at most this many requests at once. The first page is fetched alone, then 2, 4, ... so a LIMIT met by
//               the first page costs one request
// An HTTP error is an error when its page is reached: a page read ahead past the last one is dropped, whatever it was.

// how a page is fetched ahead: on its own thread, or, in the browser (DuckDB-WASM, where a build may have no threads
// and requests go through the page's own fetch), when it is read, one page at a time
#ifdef __EMSCRIPTEN__
static constexpr auto PAGE_FETCH = std::launch::deferred;
#else
static constexpr auto PAGE_FETCH = std::launch::async;
#endif

struct RecipePage {
	HttpResult response;
	bool json = false;
	int64_t records = 0;
};

struct RecipePagesState : public LocalTableFunctionState {
	// the input row being read: its arguments
	idx_t row = 0;
	bool started = false;
	string url;
	HeaderList headers;
	bool paged = false;
	string token;
	bool by_page = false;
	bool send_first = false;
	int64_t page_size = 0;
	vector<string> records;
	vector<string> masked;
	idx_t ahead = 1;
	// and where it is
	std::deque<std::pair<string, std::future<RecipePage>>> pending; // (url, page), in order
	int64_t next = 0;                                               // the token of the next page to ask for
	int64_t current = 0;                                            // the token of the next page to return
	bool first = true;                                              // the next page to ask for is the first
	bool returned = false;
	idx_t depth = 1;
};

static RecipePage FetchRecipePage(ClientContext &context, const string &url, const HeaderList &headers,
                                  const vector<string> &records) {
	RecipePage page;
	page.response = HttpRequest(context, "GET", url, headers);
	if (page.response.status < 200 || page.response.status > 299) {
		return page;
	}
	// what DuckDB's JSON functions accept, since they read the page next
	auto flags = JSONReadFlags::ALLOW_INF_AND_NAN | JSONReadFlags::ALLOW_TRAILING_COMMAS | JSONReadFlags::BIGNUM_AS_RAW;
	JSONParseError error;
	auto doc = JSONDocument::TryParse(page.response.body.data(), page.response.body.size(), error, flags);
	if (!doc) {
		return page;
	}
	page.json = true;
	auto value = doc->GetRoot();
	for (auto &key : records) {
		if (!value.IsValid() || !value.IsObject()) {
			return page;
		}
		value = value.GetMember(key);
	}
	if (value.IsValid() && value.IsArray()) {
		value.IterateArray([&](JSONValue) { page.records++; });
	}
	return page;
}

// the URL an error shows: a credential sent as a query parameter is masked
static string MaskedUrl(string url, const vector<string> &masked) {
	for (auto &name : masked) {
		duckdb_re2::RE2::GlobalReplace(&url, "([?&]" + duckdb_re2::RE2::QuoteMeta(name) + "=)[^&]*", "\\1***");
	}
	return url;
}

// the start of a body, for an error message: 300 characters, cut between characters
static string ErrorExcerpt(const string &body) {
	auto size = MinValue<idx_t>(body.size(), 300);
	while (size > 0 && size < body.size() && (body[size] & 0xC0) == 0x80) {
		size--;
	}
	return body.substr(0, size);
}

static void CheckRecipePage(const RecipePage &page, const string &url, const vector<string> &masked) {
	auto &response = page.response;
	if (response.status < 200 || response.status > 299) {
		auto status = response.status < 0 ? string("no response") : "HTTP " + std::to_string(response.status);
		throw InvalidInputException("opendata: %s %s from %s: %s", status, response.reason, MaskedUrl(url, masked),
		                            ErrorExcerpt(response.body));
	}
	if (!page.json) {
		throw InvalidInputException("opendata: %s did not answer JSON: %s", MaskedUrl(url, masked),
		                            ErrorExcerpt(response.body));
	}
}

static vector<string> StringList(const Value &value) {
	vector<string> result;
	if (!value.IsNull()) {
		for (auto &child : ListValue::GetChildren(value)) {
			result.push_back(child.ToString());
		}
	}
	return result;
}

static void StartRecipePages(RecipePagesState &state, DataChunk &input) {
	auto argument = [&](idx_t column) {
		return input.data[column].GetValue(state.row);
	};
	auto url = argument(0);
	if (url.IsNull()) {
		throw InvalidInputException("opendata: a required argument is NULL");
	}
	state.url = url.ToString();
	state.headers = argument(1).IsNull() ? HeaderList() : ReadHeaders(input.data[1], state.row);
	auto token = argument(2);
	state.paged = !token.IsNull();
	state.token = state.paged ? token.ToString() : string();
	state.by_page = argument(3).GetValue<bool>();
	state.next = argument(4).GetValue<int64_t>();
	state.current = state.next;
	state.send_first = argument(5).GetValue<bool>();
	auto page_size = argument(6);
	state.page_size = page_size.IsNull() ? 0 : page_size.GetValue<int64_t>();
	if (state.paged && state.page_size < 1) {
		throw InvalidInputException("opendata: page_size must be at least 1");
	}
	state.records = StringList(argument(7));
	state.masked = StringList(argument(8));
	state.ahead = MaxValue<idx_t>(1, NumericCast<idx_t>(argument(9).GetValue<int64_t>()));
	state.pending.clear();
	state.first = true;
	state.returned = false;
	state.depth = 1;
	state.started = true;
}

static unique_ptr<FunctionData> RecipePagesBind(ClientContext &context, TableFunctionBindInput &,
                                                vector<LogicalType> &types, vector<Identifier> &names) {
	ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
	types.push_back(LogicalType::JSON());
	names.push_back(Identifier("body"));
	return make_uniq<TableFunctionData>();
}

static unique_ptr<LocalTableFunctionState> RecipePagesInit(ExecutionContext &, TableFunctionInitInput &,
                                                           GlobalTableFunctionState *) {
	return make_uniq<RecipePagesState>();
}

static OperatorResultType RecipePagesFunction(ExecutionContext &execution, TableFunctionInput &data, DataChunk &input,
                                              DataChunk &output) {
	auto &state = data.local_state->Cast<RecipePagesState>();
	auto &context = execution.client;
	if (!state.started) {
		if (state.row >= input.size()) {
			state.row = 0;
			return OperatorResultType::NEED_MORE_INPUT;
		}
		StartRecipePages(state, input);
	}
	if (state.returned) {
		state.depth = MinValue<idx_t>(state.depth * 2, state.ahead); // asked for more: read further ahead
	}
	while (state.pending.size() < state.depth && (state.paged || state.first)) {
		auto url = state.url;
		if (state.paged && (!state.first || state.send_first)) {
			url += (StringUtil::Contains(url, "?") ? "&" : "?") + state.token + "=" + std::to_string(state.next);
		}
		state.pending.emplace_back(url, std::async(PAGE_FETCH, [&context, &state, url]() {
			                           return FetchRecipePage(context, url, state.headers, state.records);
		                           }));
		state.first = false;
		state.next += state.by_page ? 1 : state.page_size;
	}
	auto url = std::move(state.pending.front().first);
	auto page = state.pending.front().second.get();
	state.pending.pop_front();
	CheckRecipePage(page, url, state.masked);
	state.returned = true;
	state.current += state.by_page ? 1 : page.records;
	if (!state.paged || page.records < state.page_size) {
		state.pending.clear(); // the last page: the ones read ahead are past the end
		state.started = false;
		state.row++;
	} else if (!state.by_page && page.records > state.page_size) {
		// the server sent more than it was asked for: the next page starts after what it sent
		state.pending.clear();
		state.next = state.current;
	}
	output.data[0].Append(Value(std::move(page.response.body)));
	output.SetChildCardinality(1); // DuckDB sizes the input columns it passes through itself
	return OperatorResultType::HAVE_MORE_OUTPUT;
}

// ---------------------------------------------------------------- opendata_arcgis
//
// opendata_arcgis(url, bbox := 'w,s,e,n', where := '...', max_features := n): any ArcGIS FeatureServer or
// MapServer layer as a table, without a recipe. At bind time it reads the layer's fields and replaces itself with SQL
// over _opendata_arcgis_pages, which fetches the layer's GeoJSON pages as they are read: a LIMIT met by the first page
// costs one request. Pages are id ranges: cut by value when the ids are dense (most layers: 1..n), or from the list
// of matching ids (a bbox or a where leaves gaps); offsets when that list would be too long. No page asks for more
// than the server returns (its maxRecordCount), so no feature is silently left out (ST_Read stops at the first page:
// DuckDB's GDAL cannot follow ArcGIS paging).

static string UrlEncode(const string &text) {
	static const char *hex = "0123456789ABCDEF";
	string out;
	for (unsigned char c : text) {
		if (StringUtil::CharacterIsAlphaNumeric(static_cast<char>(c)) || c == '-' || c == '_' || c == '.' || c == '~') {
			out += static_cast<char>(c);
		} else {
			out += '%';
			out += hex[c >> 4];
			out += hex[c & 15];
		}
	}
	return out;
}

static string SqlString(const string &text) {
	return "'" + StringUtil::Replace(text, "'", "''") + "'";
}

static string SqlIdentifier(const string &text) {
	return "\"" + StringUtil::Replace(text, "\"", "\"\"") + "\"";
}

static string JsonString(const string &text) {
	string out = "\"";
	for (char c : text) {
		if (c == '"' || c == '\\') {
			out += '\\';
		}
		out += c;
	}
	return out + "\"";
}

static string MemberString(const JSONValue &object, const string &key) {
	auto value = object.GetMember(key);
	return value.IsString() ? value.GetString() : string();
}

struct ArcgisJson {
	unique_ptr<JSONDocument> doc;
	JSONValue root;
};

// an ArcGIS error document (HTTP 200 with {"error": ...}) is an error
static void ArcgisCheckError(const JSONValue &root, const string &url, const string &fn = "opendata_arcgis") {
	auto arcgis_error = root.GetMember("error");
	if (!arcgis_error.IsObject()) {
		return;
	}
	// the reason is in `message`, or in `details` when the message is empty (a bad where clause, a missing layer)
	auto text = MemberString(arcgis_error, "message");
	arcgis_error.GetMember("details").IterateArray([&](JSONValue detail) {
		if (detail.IsString() && !detail.GetString().empty()) {
			text += (text.empty() ? "" : " ") + detail.GetString();
		}
	});
	auto code = arcgis_error.GetMember("code");
	throw IOException("%s: %s answered error %s: %s", fn, url,
	                  code.IsNumber() ? std::to_string(static_cast<int64_t>(code.GetNumber())) : "",
	                  text.empty() ? arcgis_error.ToString() : text);
}

// GET a URL that answers JSON; an HTTP error or an ArcGIS error document is an error. `fn` names the function in
// the error
static ArcgisJson ArcgisGet(ClientContext &context, const string &url, const string &fn = "opendata_arcgis") {
	auto response = HttpRequest(context, "GET", url, HeaderList());
	if (response.status != 200) {
		throw IOException("%s: HTTP %s %s from %s", fn, response.status < 0 ? "error" : std::to_string(response.status),
		                  response.reason, url);
	}
	ArcgisJson result;
	JSONParseError error;
	result.doc = JSONDocument::TryParse(response.body.data(), response.body.size(), error);
	if (!result.doc) {
		throw IOException(fn == "opendata_arcgis" ? "%s: %s did not answer JSON (is it an ArcGIS REST URL?)"
		                                          : "%s: %s did not answer JSON",
		                  fn, url);
	}
	result.root = result.doc->GetRoot();
	ArcgisCheckError(result.root, url, fn);
	return result;
}

// A layer URL (.../FeatureServer/0); a service URL is accepted when the service has a single layer or table
static string ArcgisLayerUrl(ClientContext &context, string url) {
	auto query_start = url.find('?');
	if (query_start != string::npos) {
		url = url.substr(0, query_start);
	}
	while (StringUtil::EndsWith(url, "/")) {
		url.pop_back();
	}
	if (StringUtil::EndsWith(StringUtil::Lower(url), "/query")) {
		url = url.substr(0, url.size() - 6);
	}
	auto last = url.substr(url.rfind('/') + 1);
	if (!last.empty() && std::all_of(last.begin(), last.end(), [](char c) { return c >= '0' && c <= '9'; })) {
		return url;
	}
	auto lower = StringUtil::Lower(url);
	if (!StringUtil::EndsWith(lower, "/featureserver") && !StringUtil::EndsWith(lower, "/mapserver")) {
		throw InvalidInputException("opendata_arcgis: %s is not an ArcGIS layer: give a URL that ends in "
		                            "/FeatureServer/<layer> or /MapServer/<layer>",
		                            url);
	}
	auto service = ArcgisGet(context, url + "?f=json");
	vector<std::pair<string, string>> layers; // id, name
	for (auto key : {"layers", "tables"}) {
		service.root.GetMember(key).IterateArray([&](JSONValue layer) {
			auto id = layer.GetMember("id");
			// a group layer or a raster has no features (servers before 10.x leave out `type`)
			auto type = MemberString(layer, "type");
			auto features = type.empty() || type == "Feature Layer" || type == "Table";
			if (id.IsNumber() && !layer.GetMember("subLayerIds").IsArray() && features) {
				layers.emplace_back(std::to_string(static_cast<int64_t>(id.GetNumber())), MemberString(layer, "name"));
			}
		});
	}
	std::sort(layers.begin(), layers.end(), [](const std::pair<string, string> &a, const std::pair<string, string> &b) {
		return std::stoll(a.first) < std::stoll(b.first);
	});
	if (layers.size() == 1) {
		return url + "/" + layers[0].first;
	}
	string list;
	for (auto &layer : layers) {
		list += "\n  " + url + "/" + layer.first + "  (" + layer.second + ")";
	}
	throw InvalidInputException("opendata_arcgis: %s has %d layers: pass one of them%s", url, layers.size(),
	                            layers.empty() ? string("") : list);
}

// esriFieldType -> the column's type in the JSON read and the expression that makes its value; empty: not a column
static std::pair<string, string> ArcgisColumn(const string &esri_type, const string &value) {
	if (esri_type == "esriFieldTypeOID" || esri_type == "esriFieldTypeBigInteger") {
		return {"BIGINT", value};
	}
	if (esri_type == "esriFieldTypeInteger") {
		return {"INTEGER", value};
	}
	if (esri_type == "esriFieldTypeSmallInteger") {
		return {"SMALLINT", value};
	}
	if (esri_type == "esriFieldTypeDouble") {
		return {"DOUBLE", value};
	}
	if (esri_type == "esriFieldTypeSingle") {
		return {"FLOAT", value};
	}
	if (esri_type == "esriFieldTypeString" || esri_type == "esriFieldTypeGUID" ||
	    esri_type == "esriFieldTypeGlobalID") {
		return {"VARCHAR", value};
	}
	if (esri_type == "esriFieldTypeDate") { // GeoJSON gives milliseconds since the epoch
		return {"BIGINT", "epoch_ms(" + value + ")"};
	}
	if (esri_type == "esriFieldTypeDateOnly") {
		return {"VARCHAR", "CAST(" + value + " AS DATE)"};
	}
	if (esri_type == "esriFieldTypeTimeOnly") {
		return {"VARCHAR", "CAST(" + value + " AS TIME)"};
	}
	if (esri_type == "esriFieldTypeTimestampOffset") {
		return {"VARCHAR", "CAST(" + value + " AS TIMESTAMPTZ)"};
	}
	return {"", ""}; // geometry, blob, raster, xml
}

// a number in a statistics answer: servers spell the output field names in their own case
static bool StatisticsNumber(const JSONValue &attributes, const string &name, double &out) {
	bool found = false;
	attributes.IterateObject([&](const string &key, JSONValue value) {
		if (!found && StringUtil::CIEquals(key, name) && value.IsNumber()) {
			out = value.GetNumber();
			found = true;
		}
	});
	return found;
}

// the smallest and largest id of the matching features, and how many match; false when the layer can't say
static bool ArcgisIdStatistics(ClientContext &context, const JSONValue &layer, const string &query, const string &oid,
                               int64_t &low, int64_t &high, int64_t &count) {
	auto advanced = layer.GetMember("advancedQueryCapabilities").GetMember("supportsStatistics");
	auto basic = layer.GetMember("supportsStatistics");
	if (!(advanced.IsValid() && !advanced.IsNull() && advanced.GetBoolean()) &&
	    !(basic.IsValid() && !basic.IsNull() && basic.GetBoolean())) {
		return false;
	}
	string statistics = "[";
	for (auto kind : {"min", "max", "count"}) {
		statistics += string(statistics.size() > 1 ? "," : "") + "{\"statisticType\":\"" + kind +
		              "\",\"onStatisticField\":\"" + oid + "\",\"outStatisticFieldName\":\"opendata_" + kind + "\"}";
	}
	statistics += "]";
	double min = 0, max = 0, n = -1;
	try {
		auto answer = ArcgisGet(context, query + "&outStatistics=" + UrlEncode(statistics) + "&f=json");
		answer.root.GetMember("features").IterateArray([&](JSONValue feature) {
			auto attributes = feature.GetMember("attributes");
			StatisticsNumber(attributes, "opendata_count", n);
			if (n > 0 && !(StatisticsNumber(attributes, "opendata_min", min) &&
			               StatisticsNumber(attributes, "opendata_max", max))) {
				n = -1;
			}
		});
	} catch (IOException &) {
		return false; // a server that refuses statistics on its id field
	}
	if (n == 0) {
		count = 0; // no feature matches
		return true;
	}
	low = static_cast<int64_t>(min);
	high = static_cast<int64_t>(max);
	count = static_cast<int64_t>(n);
	return count > 0 && high >= low;
}

static string NamedString(TableFunctionBindInput &input, const char *name) {
	auto entry = input.named_parameters.find(Identifier(name));
	if (entry == input.named_parameters.end() || entry->second.IsNull()) {
		return string();
	}
	return entry->second.ToString();
}

// _opendata_arcgis_pages(layer_url, where, params, oid, page, max_features, edges): a layer's GeoJSON pages in id
// order, one row each, fetched as they are read. The first call fetches one page; each further call reads further
// ahead (2, 4, ... up to 16 pages at once), so a LIMIT met by the first page costs one request and a full read still
// fetches pages side by side. With edges, page i holds the ids from edges[i] to edges[i + 1] - 1 (servers answer an
// id range about twice as fast as a deep offset); with NULL, pages go by offset, up to max_features.
struct ArcgisPagesData : public TableFunctionData {
	string layer_url;
	string where;
	string params; // the query parameters besides where and paging
	string oid;
	int64_t page = 0;
	int64_t max_features = -1;
	bool ranges = false;
	vector<int64_t> edges;
};

struct ArcgisPage {
	string body;
	int64_t requested = 0;
	int64_t features = 0;
	bool more = false; // the server said more features match (exceededTransferLimit)
};

struct ArcgisPagesState : public GlobalTableFunctionState {
	std::deque<std::future<ArcgisPage>> pending; // in id order; a future's destructor waits for its request
	int64_t next_offset = 0;                     // the next page's offset, or its index in edges
	idx_t depth = 1;
	idx_t returned = 0;
	bool end = false;

	idx_t MaxThreads() const override {
		return 1; // pages are fetched side by side by the read-ahead, and returned in order
	}
};

static ArcgisPage ArcgisFetchPage(ClientContext &context, const string &url, int64_t requested) {
	auto response = HttpRequest(context, "GET", url, HeaderList());
	if (response.status != 200) {
		throw IOException("opendata_arcgis: HTTP %s %s from %s",
		                  response.status < 0 ? "error" : std::to_string(response.status), response.reason, url);
	}
	JSONParseError error;
	auto doc = JSONDocument::TryParse(response.body.data(), response.body.size(), error);
	if (!doc) {
		throw IOException("opendata_arcgis: %s did not answer JSON", url);
	}
	auto root = doc->GetRoot();
	ArcgisCheckError(root, url);
	ArcgisPage page;
	page.requested = requested;
	root.GetMember("features").IterateArray([&](JSONValue) { page.features++; });
	auto flag = root.GetMember("exceededTransferLimit");
	if (!flag.IsValid() || flag.IsNull()) {
		flag = root.GetMember("properties").GetMember("exceededTransferLimit");
	}
	page.more = flag.IsValid() && !flag.IsNull() && flag.GetBoolean();
	page.body = std::move(response.body);
	return page;
}

static unique_ptr<FunctionData> ArcgisPagesBind(ClientContext &context, TableFunctionBindInput &input,
                                                vector<LogicalType> &types, vector<Identifier> &names) {
	auto data = make_uniq<ArcgisPagesData>();
	ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
	data->layer_url = input.inputs[0].ToString();
	data->where = input.inputs[1].ToString();
	data->params = input.inputs[2].ToString();
	data->oid = input.inputs[3].ToString();
	data->page = input.inputs[4].GetValue<int64_t>();
	data->max_features = input.inputs[5].GetValue<int64_t>();
	data->ranges = !input.inputs[6].IsNull();
	if (data->ranges) {
		for (auto &edge : ListValue::GetChildren(input.inputs[6])) {
			data->edges.push_back(edge.GetValue<int64_t>());
		}
	}
	types.push_back(LogicalType::VARCHAR);
	names.push_back(Identifier("body"));
	return std::move(data);
}

static unique_ptr<GlobalTableFunctionState> ArcgisPagesInit(ClientContext &, TableFunctionInitInput &) {
	return make_uniq<ArcgisPagesState>();
}

static void ArcgisPagesFunction(ClientContext &context, TableFunctionInput &input, DataChunk &output) {
	auto &data = input.bind_data->Cast<ArcgisPagesData>();
	auto &state = input.global_state->Cast<ArcgisPagesState>();
	if (state.returned > 0) {
		state.depth = MinValue<idx_t>(state.depth * 2, 16); // asked for more: read further ahead
	}
	auto query = data.layer_url + "/query?where=";
	if (data.ranges) {
		while (state.pending.size() < state.depth && state.next_offset + 1 < static_cast<int64_t>(data.edges.size())) {
			auto first = data.edges[state.next_offset];
			auto last = data.edges[state.next_offset + 1] - 1;
			auto url = query +
			           UrlEncode("(" + data.where + ") AND " + data.oid + " >= " + std::to_string(first) + " AND " +
			                     data.oid + " <= " + std::to_string(last)) +
			           data.params;
			state.pending.push_back(
			    std::async(PAGE_FETCH, [&context, url]() { return ArcgisFetchPage(context, url, -1); }));
			state.next_offset++;
		}
	} else {
		auto limit = data.max_features < 0 ? NumericLimits<int64_t>::Maximum() : data.max_features;
		while (!state.end && state.pending.size() < state.depth && state.next_offset < limit) {
			auto count = MinValue<int64_t>(data.page, limit - state.next_offset);
			auto url = query + UrlEncode(data.where) + data.params + "&orderByFields=" + UrlEncode(data.oid) +
			           "&resultOffset=" + std::to_string(state.next_offset) +
			           "&resultRecordCount=" + std::to_string(count);
			state.pending.push_back(
			    std::async(PAGE_FETCH, [&context, url, count]() { return ArcgisFetchPage(context, url, count); }));
			state.next_offset += count;
		}
	}
	if (state.pending.empty()) {
		return;
	}
	auto page = state.pending.front().get();
	state.pending.pop_front();
	if (!data.ranges && (page.features == 0 || (!page.more && page.features < page.requested))) {
		state.end = true; // the last page: the ones fetched after it are past the end
		state.pending.clear();
	}
	state.returned++;
	output.data[0].Append(Value(std::move(page.body)));
	output.CheckCardinality(1);
}

static unique_ptr<TableRef> ArcgisSubquery(const string &sql, const char *alias = "opendata_arcgis") {
	auto parser = Parser::GetBuiltinParser();
	parser.ParseQuery(sql);
	if (parser.statements.size() != 1 || parser.statements[0]->type != StatementType::SELECT_STATEMENT) {
		throw InternalException("opendata_arcgis: the query it built is not one SELECT");
	}
	auto select = unique_ptr_cast<SQLStatement, SelectStatement>(std::move(parser.statements[0]));
	return make_uniq<SubqueryRef>(std::move(select), Identifier(alias));
}

static unique_ptr<TableRef> ArcgisBindReplace(ClientContext &context, TableFunctionBindInput &input) {
	if (input.inputs[0].IsNull()) {
		throw InvalidInputException("opendata_arcgis: the URL is NULL");
	}
	ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
	auto layer_url = ArcgisLayerUrl(context, input.inputs[0].ToString());
	auto where = NamedString(input, "where");
	if (where.empty()) {
		where = "1=1";
	}
	// max_features: read at most this many, requesting only the pages they take
	int64_t limit = -1;
	auto limit_entry = input.named_parameters.find(Identifier("max_features"));
	if (limit_entry != input.named_parameters.end() && !limit_entry->second.IsNull()) {
		limit = limit_entry->second.GetValue<int64_t>();
		if (limit < 0) {
			throw InvalidInputException("opendata_arcgis: max_features must be 0 or more; got %d", limit);
		}
	}

	// the bbox, as the query parameters that ask for features in it
	string spatial;
	auto bbox = NamedString(input, "bbox");
	if (!bbox.empty()) {
		auto parts = StringUtil::Split(bbox, ',');
		vector<double> c;
		for (auto &part : parts) {
			try {
				c.push_back(std::stod(StringUtil::Replace(part, " ", "")));
			} catch (std::exception &) {
				c.clear();
				break;
			}
		}
		if (c.size() != 4 || c[0] >= c[2] || c[1] >= c[3] || c[0] < -180 || c[2] > 180 || c[1] < -90 || c[3] > 90) {
			throw InvalidInputException("opendata_arcgis: bbox must be 'west,south,east,north' in degrees "
			                            "(EPSG:4326), west < east and south < north; got '%s'",
			                            bbox);
		}
		spatial = "&geometry=" + UrlEncode(bbox) +
		          "&geometryType=esriGeometryEnvelope&inSR=4326&spatialRel=esriSpatialRelIntersects";
	}

	auto layer = ArcgisGet(context, layer_url + "?f=json");
	auto capabilities = MemberString(layer.root, "capabilities");
	if (!capabilities.empty() && capabilities.find("Query") == string::npos) {
		throw InvalidInputException("opendata_arcgis: %s cannot be queried (its capabilities are %s): it is "
		                            "probably a picture of a map, with no features",
		                            layer_url, capabilities);
	}
	// features per page: what the server allows, and fewer for heavy geometry, so a page's body stays a few MB
	auto geometry_type = MemberString(layer.root, "geometryType");
	idx_t page = geometry_type == "esriGeometryPolygon" ? 500 : geometry_type == "esriGeometryPolyline" ? 1000 : 2000;
	auto max_records = layer.root.GetMember("maxRecordCount");
	if (max_records.IsNumber() && max_records.GetNumber() > 0) {
		page = MinValue<idx_t>(page, static_cast<idx_t>(max_records.GetNumber()));
	}
	auto oid = MemberString(layer.root, "objectIdField");
	vector<string> values, structure; // structure: json_transform's {"name": "TYPE"} for each field
	layer.root.GetMember("fields").IterateArray([&](JSONValue field) {
		auto name = MemberString(field, "name");
		auto type = MemberString(field, "type");
		if (type == "esriFieldTypeOID" && oid.empty()) {
			oid = name;
		}
		auto column = ArcgisColumn(type, "f.properties." + SqlIdentifier(name));
		if (!name.empty() && !column.first.empty()) {
			structure.push_back(JsonString(name) + ": " + JsonString(column.first));
			values.push_back(column.second + " AS " + SqlIdentifier(name));
		}
	});
	if (oid.empty()) {
		throw InvalidInputException("opendata_arcgis: %s has no object id field, so it cannot be read page by page",
		                            layer_url);
	}
	bool has_geometry = !geometry_type.empty();
	if (has_geometry) {
		ExtensionHelper::TryAutoLoadExtension(context, "spatial");
		if (!context.db->ExtensionIsLoaded("spatial")) {
			throw InvalidInputException("opendata_arcgis: %s has geometry, which needs the spatial extension: "
			                            "INSTALL spatial; LOAD spatial;",
			                            layer_url);
		}
	}

	// pages: offsets for max_features (the first ones by id, no statistics needed); otherwise id ranges, cut by value
	// when the ids are dense, or from the list of matching ids, which a bbox or a where leaves with gaps; offsets
	// again when that list would be long (over 100,000 ids)
	auto query = layer_url + "/query?where=" + UrlEncode(where) + spatial;
	auto paging = layer.root.GetMember("advancedQueryCapabilities").GetMember("supportsPagination");
	bool offsets = paging.IsValid() && !paging.IsNull() && paging.GetBoolean();
	bool ranges = true;
	vector<int64_t> edges; // page i: the ids from edges[i] to edges[i + 1] - 1
	int64_t low = 0, high = 0, count = -1;
	if (limit >= 0 && offsets) {
		ranges = false;
	} else if (limit != 0 && ArcgisIdStatistics(context, layer.root, query, oid, low, high, count) && count == 0) {
		// no feature matches: no page
	} else if (limit < 0 && count > 0 && static_cast<double>(high - low + 1) <= 1.25 * static_cast<double>(count)) {
		for (int64_t first = low; first <= high; first += static_cast<int64_t>(page)) {
			edges.push_back(first);
		}
		edges.push_back(high + 1);
	} else if (limit != 0 && (!offsets || (count >= 0 && count <= 100000))) {
		auto id_doc = ArcgisGet(context, query + "&returnIdsOnly=true&f=json");
		vector<int64_t> ids;
		id_doc.root.GetMember("objectIds").IterateArray([&](JSONValue id) {
			if (id.IsNumber()) {
				ids.push_back(static_cast<int64_t>(id.GetNumber()));
			}
		});
		std::sort(ids.begin(), ids.end());
		if (limit >= 0 && ids.size() > static_cast<idx_t>(limit)) {
			ids.resize(static_cast<idx_t>(limit)); // a server that can't page by offset: the first ids only
		}
		for (idx_t i = 0; i < ids.size(); i += page) {
			edges.push_back(ids[i]);
		}
		if (!ids.empty()) {
			edges.push_back(ids.back() + 1);
		}
	} else if (limit != 0) {
		ranges = false;
	}
	string edge_list;
	for (auto edge : edges) {
		edge_list += (edge_list.empty() ? "" : ", ") + std::to_string(edge);
	}

	// json_transform, not a cast, reads the pages: it ignores the keys it is not asked for (a feature's type and id),
	// as read_json does. With no page, the columns are still there
	if (has_geometry) {
		values.push_back("CASE WHEN json_type(f.geometry) = 'OBJECT' THEN ST_GeomFromGeoJSON(f.geometry) END AS "
		                 "geometry");
	}
	auto shape =
	    "{\"features\": [{\"properties\": {" + StringUtil::Join(structure, ", ") + "}, \"geometry\": \"JSON\"}]}";
	return ArcgisSubquery("SELECT " + StringUtil::Join(values, ", ") + " FROM (SELECT unnest(json_transform(body, " +
	                      SqlString(shape) + ").features) AS f FROM _opendata_arcgis_pages(" + SqlString(layer_url) +
	                      ", " + SqlString(where) + ", " + SqlString(spatial + "&outFields=%2A&outSR=4326&f=geojson") +
	                      ", " + SqlString(oid) + ", " + std::to_string(page) + ", " + std::to_string(limit) + ", " +
	                      (ranges ? "[" + edge_list + "]::BIGINT[]" : string("NULL")) + "))");
}

static unique_ptr<FunctionData> ArcgisBind(ClientContext &, TableFunctionBindInput &, vector<LogicalType> &,
                                           vector<Identifier> &) {
	throw InternalException("opendata_arcgis is replaced at bind time");
}

static void ArcgisFunction(ClientContext &, TableFunctionInput &, DataChunk &) {
	throw InternalException("opendata_arcgis is replaced at bind time");
}

// ---------------------------------------------------------------- opendata_portolan
//
// opendata_portolan(url, bbox := 'w,s,e,n', where := '...', max_features := n): the GeoParquet of a Portolan (STAC)
// collection as a table. `url` is a collection.json, a catalog.json with one collection, or the .parquet itself. At
// bind time it finds the collection's GeoParquet asset, asks DuckDB for its columns (and so the geometry's CRS), and
// replaces itself with read_parquet over it: a bbox reads only the row groups whose bbox column overlaps it (in the
// file's CRS), and the geometry comes back in longitude/latitude, as opendata_arcgis gives it.

// an href, relative to the JSON document it is in
static string ResolveHref(const string &base, const string &href) {
	if (href.find("://") != string::npos) {
		return href;
	}
	auto scheme_end = base.find("://");
	auto root_end = scheme_end == string::npos ? string::npos : base.find('/', scheme_end + 3);
	if (!href.empty() && href[0] == '/') {
		return (root_end == string::npos ? base : base.substr(0, root_end)) + href;
	}
	auto dir = base.substr(0, base.find('?'));
	dir = dir.substr(0, dir.rfind('/') + 1);
	auto rest = href;
	while (true) {
		if (StringUtil::StartsWith(rest, "./")) {
			rest = rest.substr(2);
		} else if (StringUtil::StartsWith(rest, "../")) {
			rest = rest.substr(3);
			auto up = dir.rfind('/', dir.size() >= 2 ? dir.size() - 2 : 0);
			if (up != string::npos && (root_end == string::npos || up >= root_end)) {
				dir = dir.substr(0, up + 1);
			}
		} else {
			break;
		}
	}
	return dir + rest;
}

static bool IsParquetUrl(const string &url) {
	return StringUtil::EndsWith(StringUtil::Lower(url.substr(0, url.find('?'))), ".parquet");
}

static bool IsParquetAsset(const JSONValue &asset) {
	auto type = StringUtil::Lower(MemberString(asset, "type"));
	return type.find("parquet") != string::npos || IsParquetUrl(MemberString(asset, "href"));
}

static bool HasRole(const JSONValue &asset, const string &role) {
	bool found = false;
	asset.GetMember("roles").IterateArray(
	    [&](JSONValue r) { found = found || (r.IsString() && r.GetString() == role); });
	return found;
}

// The GeoParquet a URL points at: the URL itself, or the data asset of the collection (or the one collection of the
// catalog) it names
static string PortolanDataUrl(ClientContext &context, const string &url, int depth = 0) {
	if (IsParquetUrl(url)) {
		return url;
	}
	auto doc = ArcgisGet(context, url, "opendata_portolan");
	auto type = MemberString(doc.root, "type");
	if (type == "Catalog" || (type.empty() && !doc.root.GetMember("assets").IsObject())) {
		vector<std::pair<string, string>> children; // href, title
		doc.root.GetMember("links").IterateArray([&](JSONValue link) {
			if (MemberString(link, "rel") == "child") {
				children.emplace_back(ResolveHref(url, MemberString(link, "href")), MemberString(link, "title"));
			}
		});
		if (children.size() == 1 && depth < 4) {
			return PortolanDataUrl(context, children[0].first, depth + 1);
		}
		string list;
		for (auto &child : children) {
			list += "\n  " + child.first + (child.second.empty() ? "" : "  (" + child.second + ")");
		}
		throw InvalidInputException("opendata_portolan: %s is a catalog with %d children: pass one of them%s", url,
		                            children.size(), list);
	}
	// the data: the asset called `data`, else the one GeoParquet with the data role, else the one GeoParquet
	vector<std::pair<string, string>> parquet, data; // key, href
	string named;
	doc.root.GetMember("assets").IterateObject([&](const string &key, JSONValue asset) {
		if (!IsParquetAsset(asset)) {
			return;
		}
		auto href = ResolveHref(url, MemberString(asset, "href"));
		parquet.emplace_back(key, href);
		if (HasRole(asset, "data")) {
			data.emplace_back(key, href);
		}
		if (key == "data") {
			named = href;
		}
	});
	if (!named.empty()) {
		return named;
	}
	auto &candidates = data.empty() ? parquet : data;
	if (candidates.size() == 1) {
		return candidates[0].second;
	}
	if (candidates.empty()) {
		bool items = false;
		doc.root.GetMember("links").IterateArray(
		    [&](JSONValue link) { items = items || MemberString(link, "rel") == "item"; });
		throw InvalidInputException(items ? "opendata_portolan: %s keeps its data in items, not in a GeoParquet of the "
		                                    "collection: pass the URL of an item's .parquet"
		                                  : "opendata_portolan: %s has no GeoParquet asset (it may hold rasters or "
		                                    "tiles only)",
		                            url);
	}
	string list;
	for (auto &c : candidates) {
		list += "\n  " + c.second + "  (" + c.first + ")";
	}
	throw InvalidInputException("opendata_portolan: %s has %d GeoParquet assets: pass the URL of one of them%s", url,
	                            candidates.size(), list);
}

// 'west,south,east,north' in degrees, or an error naming the function
static vector<double> ParseBbox(const string &bbox, const char *fn) {
	vector<double> c;
	for (auto &part : StringUtil::Split(bbox, ',')) {
		try {
			c.push_back(std::stod(StringUtil::Replace(part, " ", "")));
		} catch (std::exception &) {
			c.clear();
			break;
		}
	}
	if (c.size() != 4 || c[0] >= c[2] || c[1] >= c[3] || c[0] < -180 || c[2] > 180 || c[1] < -90 || c[3] > 90) {
		throw InvalidInputException("%s: bbox must be 'west,south,east,north' in degrees (EPSG:4326), west < east and "
		                            "south < north; got '%s'",
		                            fn, bbox);
	}
	return c;
}

static string SqlDouble(double v) {
	char buffer[64];
	snprintf(buffer, sizeof(buffer), "%.17g", v);
	return buffer;
}

// The columns read_parquet gives for a file, bound by the caller's own context: no query runs, and the footer read
// here is the one the query reads again, from DuckDB's file cache. A connection of its own would do the same, but in
// DuckDB-Wasm its first read of a file goes to a client that can't run in a browser.
static vector<std::pair<string, LogicalType>> FileColumns(ClientContext &context, const string &url) {
	Parser parser(context);
	parser.ParseQuery("SELECT * FROM read_parquet(" + SqlString(url) + ")");
	auto binder = Binder::CreateBinder(context);
	auto bound = binder->Bind(*parser.statements[0]);
	vector<std::pair<string, LogicalType>> columns;
	for (idx_t i = 0; i < bound.names.size(); i++) {
		columns.emplace_back(bound.names[i].GetIdentifierName(), bound.types[i]);
	}
	return columns;
}

static unique_ptr<TableRef> PortolanBindReplace(ClientContext &context, TableFunctionBindInput &input) {
	if (input.inputs[0].IsNull()) {
		throw InvalidInputException("opendata_portolan: the URL is NULL");
	}
	ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
	ExtensionHelper::TryAutoLoadExtension(context, "spatial");
	auto data = PortolanDataUrl(context, input.inputs[0].ToString());
	auto where = NamedString(input, "where");
	int64_t limit = -1;
	auto limit_entry = input.named_parameters.find(Identifier("max_features"));
	if (limit_entry != input.named_parameters.end() && !limit_entry->second.IsNull()) {
		limit = limit_entry->second.GetValue<int64_t>();
		if (limit < 0) {
			throw InvalidInputException("opendata_portolan: max_features must be 0 or more; got %d", limit);
		}
	}
	auto bbox = NamedString(input, "bbox");

	// the file's columns, the geometry's CRS among them
	vector<std::pair<string, LogicalType>> described;
	try {
		described = FileColumns(context, data);
	} catch (std::exception &e) {
		ErrorData error(e);
		throw IOException("opendata_portolan: %s can't be read: %s", data, error.RawMessage());
	}
	vector<string> columns;
	string geometry, crs, covering;
	for (auto &column : described) {
		auto &name = column.first;
		auto type = column.second.ToString();
		columns.push_back(name);
		if (geometry.empty() && StringUtil::StartsWith(type, "GEOMETRY")) {
			geometry = name;
			auto open = type.find("('");
			if (open != string::npos && type.size() >= open + 4) {
				crs = StringUtil::Replace(type.substr(open + 2, type.size() - open - 4), "''", "'");
			}
		}
	}
	// GeoParquet 1.1's covering column: per-row bounds, whose statistics let read_parquet skip row groups
	for (auto &name : columns) {
		if (!geometry.empty() && (name == "bbox" || name == geometry + "_bbox")) {
			covering = name;
		}
	}
	auto crs_upper = StringUtil::Upper(crs);
	bool lonlat = crs.empty() || crs_upper == "OGC:CRS84" || crs_upper == "EPSG:4326";
	if (!geometry.empty() && (!lonlat || !bbox.empty()) && !context.db->ExtensionIsLoaded("spatial")) {
		throw InvalidInputException("opendata_portolan: %s has geometry in %s, which needs the spatial extension: "
		                            "INSTALL spatial; LOAD spatial;",
		                            data, lonlat ? "longitude/latitude" : crs);
	}

	vector<string> filters;
	if (!bbox.empty()) {
		if (geometry.empty()) {
			throw InvalidInputException("opendata_portolan: %s has no geometry column, so it can't be read by bbox",
			                            data);
		}
		auto c = ParseBbox(bbox, "opendata_portolan");
		// the bbox in the file's CRS: an outline (projected, its edges bend), and its extent for the covering column
		auto box = "ST_MakeEnvelope(" + SqlDouble(c[0]) + ", " + SqlDouble(c[1]) + ", " + SqlDouble(c[2]) + ", " +
		           SqlDouble(c[3]) + ")";
		string outline = box;
		if (!lonlat) {
			// 16 points a side: a projected box's edges bend, and its corners alone would miss what is near them
			string ring;
			const int steps = 16;
			auto point = [&](double x, double y) {
				ring += (ring.empty() ? "" : ", ") + SqlDouble(x) + " " + SqlDouble(y);
			};
			for (int i = 0; i < steps; i++) {
				point(c[0] + (c[2] - c[0]) * i / steps, c[1]);
			}
			for (int i = 0; i < steps; i++) {
				point(c[2], c[1] + (c[3] - c[1]) * i / steps);
			}
			for (int i = 0; i < steps; i++) {
				point(c[2] - (c[2] - c[0]) * i / steps, c[3]);
			}
			for (int i = 0; i < steps; i++) {
				point(c[0], c[3] - (c[3] - c[1]) * i / steps);
			}
			point(c[0], c[1]);
			// a constant: DuckDB works it out once, before it compares row groups' statistics with its extent
			outline = "ST_Transform(ST_GeomFromText(" + SqlString("POLYGON ((" + ring + "))") + "), 'OGC:CRS84', " +
			          SqlString(crs) + ", always_xy := true)";
		}
		if (!covering.empty()) {
			auto col = SqlIdentifier(covering);
			// the bbox's extent in the file's CRS
			string xmin = SqlDouble(c[0]), ymin = SqlDouble(c[1]), xmax = SqlDouble(c[2]), ymax = SqlDouble(c[3]);
			if (!lonlat) {
				xmin = "ST_XMin(" + outline + ")";
				ymin = "ST_YMin(" + outline + ")";
				xmax = "ST_XMax(" + outline + ")";
				ymax = "ST_YMax(" + outline + ")";
			}
			filters.push_back(col + ".xmin <= " + xmax + " AND " + col + ".xmax >= " + xmin + " AND " + col +
			                  ".ymin <= " + ymax + " AND " + col + ".ymax >= " + ymin);
		}
		filters.push_back("ST_Intersects(" + SqlIdentifier(geometry) + ", " + outline + ")");
	}
	if (!where.empty()) {
		filters.push_back("(" + where + ")");
	}

	// every column as it is; the geometry in longitude/latitude, without the covering column, whose bounds are in the
	// file's CRS
	string select;
	if (geometry.empty() || lonlat) {
		select = "*";
	} else {
		select = "* EXCLUDE (" + SqlIdentifier(geometry) + (covering.empty() ? "" : ", " + SqlIdentifier(covering)) +
		         "), ST_Transform(" + SqlIdentifier(geometry) + ", 'OGC:CRS84', always_xy := true) AS " +
		         SqlIdentifier(geometry);
	}
	auto sql = "SELECT " + select + " FROM read_parquet(" + SqlString(data) + ")";
	if (!filters.empty()) {
		sql += " WHERE " + StringUtil::Join(filters, " AND ");
	}
	if (limit >= 0) {
		sql += " LIMIT " + std::to_string(limit);
	}
	return ArcgisSubquery(sql, "opendata_portolan");
}

// ---------------------------------------------------------------- opendata_search
//
// opendata_search(query, bbox := 'w,s,e,n', kind := 'function' | 'arcgis' | 'portolan', k := 10): the functions the
// recipes define, and the ArcGIS services and Portolan (GeoParquet) collections of the catalog (catalog.parquet, the
// opendata_catalog_url setting) that best match the words, in one ranking. The functions come from the macros this
// extension holds, so a search lists only functions it can call, and works without the network: when the catalog can't
// be read, the search has the functions only. The ranking is the _opendata_search_functions and
// _opendata_search_catalog macros; this passes the second one the setting when the query is bound, since a macro that
// read the setting would read the catalog when it is created.

static bool CatalogReadable(ClientContext &context, const string &catalog) {
	try {
		return FileSystem::GetFileSystem(context).FileExists(catalog);
	} catch (std::exception &) {
		return false; // offline, or the server refused
	}
}

static unique_ptr<TableRef> SearchBindReplace(ClientContext &context, TableFunctionBindInput &input) {
	auto query = input.inputs[0].IsNull() ? string() : input.inputs[0].ToString();
	auto bbox = NamedString(input, "bbox");
	auto kind = StringUtil::Lower(NamedString(input, "kind"));
	if (!kind.empty() && kind != "function" && kind != "arcgis" && kind != "portolan") {
		throw InvalidInputException(
		    "opendata_search: kind must be 'function', 'arcgis' or 'portolan' (or NULL for all); got '%s'", kind);
	}
	int64_t k = 10;
	auto k_entry = input.named_parameters.find(Identifier("k"));
	if (k_entry != input.named_parameters.end() && !k_entry->second.IsNull()) {
		k = k_entry->second.GetValue<int64_t>();
	}
	vector<string> parts;
	if (kind.empty() || kind == "function") {
		parts.push_back("SELECT * FROM _opendata_search_functions(" + SqlString(query) + ")");
	}
	if (kind != "function") {
		Value value;
		string catalog = DEFAULT_CATALOG_URL;
		if (context.TryGetCurrentSetting(Identifier("opendata_catalog_url"), value) && !value.IsNull()) {
			catalog = value.ToString();
		}
		ExtensionHelper::TryAutoLoadExtension(context, "httpfs");
		if (CatalogReadable(context, catalog)) {
			auto kinds = kind.empty() ? string("['arcgis', 'portolan']") : "[" + SqlString(kind) + "]";
			parts.push_back("SELECT * FROM _opendata_search_catalog(" + SqlString(catalog) + ", " + SqlString(query) +
			                ", " + (bbox.empty() ? string("NULL") : SqlString(bbox)) + ", " + kinds + ")");
		} else if (!kind.empty()) {
			throw IOException("opendata_search: the catalog %s can't be read (offline?): set opendata_catalog_url to a "
			                  "copy of catalog.parquet",
			                  catalog);
		}
	}
	// more of the words first, then those found in a name, title or tags (_rank); among equals a function, which is
	// tested and documented, before a service; then the score. No words and a bbox: the smallest extent first
	return ArcgisSubquery("SELECT * EXCLUDE (_rank) FROM (" + StringUtil::Join(parts, " UNION ALL ") +
	                          ") ORDER BY _rank DESC, kind = 'function' DESC, score DESC NULLS LAST, "
	                          "(bbox[3] - bbox[1]) * (bbox[4] - bbox[2]) NULLS LAST, title LIMIT " +
	                          std::to_string(k),
	                      "opendata_search");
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
	TableFunction recipe_pages("_opendata_pages",
	                           {LogicalType::VARCHAR, LogicalType::MAP(LogicalType::VARCHAR, LogicalType::VARCHAR),
	                            LogicalType::VARCHAR, LogicalType::BOOLEAN, LogicalType::BIGINT, LogicalType::BOOLEAN,
	                            LogicalType::BIGINT, LogicalType::LIST(LogicalType::VARCHAR),
	                            LogicalType::LIST(LogicalType::VARCHAR), LogicalType::BIGINT},
	                           nullptr, RecipePagesBind, nullptr, RecipePagesInit);
	recipe_pages.in_out_function = RecipePagesFunction;
	loader.RegisterFunction(recipe_pages);
	TableFunction arcgis("opendata_arcgis", {LogicalType::VARCHAR}, ArcgisFunction, ArcgisBind);
	arcgis.bind_replace = ArcgisBindReplace;
	arcgis.GetSignature().WithTypedKwargs("options", [](TypedKwargs &options) {
		options.Add("bbox", LogicalType::VARCHAR)
		    .Add("where", LogicalType::VARCHAR)
		    .Add("max_features", LogicalType::BIGINT);
	});
	loader.RegisterFunction(arcgis);
	TableFunction pages("_opendata_arcgis_pages",
	                    {LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR, LogicalType::VARCHAR,
	                     LogicalType::BIGINT, LogicalType::BIGINT, LogicalType::LIST(LogicalType::BIGINT)},
	                    ArcgisPagesFunction, ArcgisPagesBind, ArcgisPagesInit);
	loader.RegisterFunction(pages);
	TableFunction portolan("opendata_portolan", {LogicalType::VARCHAR}, ArcgisFunction, ArcgisBind);
	portolan.bind_replace = PortolanBindReplace;
	portolan.GetSignature().WithTypedKwargs("options", [](TypedKwargs &options) {
		options.Add("bbox", LogicalType::VARCHAR)
		    .Add("where", LogicalType::VARCHAR)
		    .Add("max_features", LogicalType::BIGINT);
	});
	loader.RegisterFunction(portolan);
	TableFunction search("opendata_search", {LogicalType::VARCHAR}, ArcgisFunction, ArcgisBind);
	search.bind_replace = SearchBindReplace;
	search.GetSignature().WithTypedKwargs("options", [](TypedKwargs &options) {
		options.Add("bbox", LogicalType::VARCHAR).Add("kind", LogicalType::VARCHAR).Add("k", LogicalType::BIGINT);
	});
	loader.RegisterFunction(search);

	auto &config = DBConfig::GetConfig(loader.GetDatabaseInstance());
	config.AddExtensionOption(
	    Identifier("opendata_recipes_url"),
	    "Where opendata_update() downloads recipes: a URL ending in /, holding recipes-r<runtime>.sql",
	    LogicalType::VARCHAR, Value(DEFAULT_RECIPES_URL));
	config.AddExtensionOption(
	    Identifier("opendata_catalog_url"),
	    "The catalog opendata_search reads ArcGIS services and Portolan collections from: catalog.parquet, a URL or a "
	    "local path",
	    LogicalType::VARCHAR, Value(DEFAULT_CATALOG_URL));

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
