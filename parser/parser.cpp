#include <cpr/cpr.h>
#include <nlohmann/json.hpp>
#include <openssl/sha.h>
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

#include <chrono>
#include <climits>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <set>
#include <stdexcept>
#include <string>
#include <thread>
#include <vector>

using nlohmann::json;
using std::string;
namespace fs = std::filesystem;

void extract_html(const string& html, const string& platform_id, json& result);

struct Platform {
    string id, title, prefix;
};

const Platform yandex{"yandex", "Яндекс Исполнители", "https://uslugi.yandex.ru/2-saint-petersburg/category"};
const Platform profi{"profi", "Профи.ру", "https://profi.ru/geo-spb/remont/"};
const Platform gis{"2gis", "2ГИС", "https://2gis.ru/spb/search/"};
const string user_agent = "ITMO-Search-Pilot/1.0";
const string category = "Сантехника и подключение бытовой техники";

string now_utc() {
    const auto now = std::time(nullptr);
    const auto* utc = std::gmtime(&now);
    char buf[21];
    if (!utc || !std::strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", utc))
        throw std::runtime_error("Не удалось определить время UTC");
    return buf;
}

// Только при импорте архива разрешается указать фактический день исходного сбора.
string capture_date(const string& value) {
    std::tm parsed{};
    std::istringstream input(value);
    input >> std::get_time(&parsed, "%Y-%m-%d");
    char canonical[11];
    if (input.fail() || value.size() != 10 || timegm(&parsed) < 0 ||
        !std::strftime(canonical, sizeof canonical, "%Y-%m-%d", &parsed) ||
        value != canonical || value > now_utc().substr(0, 10))
        throw std::runtime_error("Ожидается фактическая дата сбора YYYY-MM-DD по UTC");
    return value;
}

string encoded(const string& query) {
    constexpr char digits[] = "0123456789ABCDEF";
    string result;
    for (unsigned char c : query) {
        if ((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
            (c >= '0' && c <= '9') || c == '-' || c == '_' || c == '.' || c == '~')
            result += c;
        else {
            result += '%';
            result += digits[c >> 4];
            result += digits[c & 15];
        }
    }
    return result;
}

string search_url(const Platform& platform, const string& query) {
    if (platform.id == "profi") return platform.prefix + "santehnika/";
    return platform.prefix + (platform.id == "yandex" ? "?text=" : "") + encoded(query);
}

string sha256(const string& data) {
    unsigned char hash[SHA256_DIGEST_LENGTH];
    if (!SHA256(reinterpret_cast<const unsigned char*>(data.data()), data.size(), hash))
        throw std::runtime_error("Ошибка SHA-256");
    constexpr char digits[] = "0123456789abcdef";
    string hex;
    for (unsigned char c : hash) {
        hex += digits[c >> 4];
        hex += digits[c & 15];
    }
    return hex;
}

// Один писатель на каталог среза. При аварийном завершении блокировка снимается ОС.
class SnapshotLock {
    int fd;
public:
    explicit SnapshotLock(const fs::path& dir) : fd(open(dir.c_str(), O_RDONLY | O_DIRECTORY)) {
        if (fd < 0 || flock(fd, LOCK_EX | LOCK_NB) != 0) {
            if (fd >= 0) close(fd);
            throw std::runtime_error("Не удалось заблокировать каталог " + dir.string());
        }
    }
    ~SnapshotLock() { close(fd); }
    SnapshotLock(const SnapshotLock&) = delete;
    SnapshotLock& operator=(const SnapshotLock&) = delete;
};

void write_atomic(const fs::path& path, const string& data) {
    const auto tmp = path.string() + ".tmp";
    std::ofstream out(tmp, std::ios::binary);
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out << data;
    out.close();
    fs::rename(tmp, path);
}

string read_file(const fs::path& file) {
    const auto size = fs::file_size(file);
    if (size > INT_MAX) throw std::runtime_error("Слишком большой файл " + file.string());
    string data(size, '\0');
    std::ifstream in(file, std::ios::binary);
    if (!in.read(data.data(), static_cast<std::streamsize>(size)))
        throw std::runtime_error("Не удалось прочитать " + file.string());
    return data;
}

json parse_json(const string& data) {
    // Обычный json::parse молча перезаписывает первый запрос при повторе ключа.
    std::vector<std::set<string>> keys;
    return json::parse(data, [&](int, json::parse_event_t event, json& value) {
        if (event == json::parse_event_t::object_start) keys.emplace_back();
        if (event == json::parse_event_t::key && !keys.back().insert(value.get<string>()).second)
            throw std::runtime_error("Повтор ключа: " + value.get<string>());
        if (event == json::parse_event_t::object_end) keys.pop_back();
        return true;
    });
}

void write_json(const fs::path& path, const json& value) {
    write_atomic(path, value.dump(2, ' ', false, json::error_handler_t::replace) + "\n");
}

bool local_test(const string& address) {
    const string prefix = "http://127.0.0.1:";
    if (address.rfind(prefix, 0) != 0) return false;
    const auto slash = address.find('/', prefix.size());
    return slash != string::npos && slash > prefix.size() &&
           address.find_first_not_of("0123456789", prefix.size()) == slash;
}

json scenarios_from(const fs::path& path, const Platform& platform, const string& mode) {
    auto scenarios = parse_json(read_file(path));
    if (!scenarios.is_object() || scenarios.empty())
        throw std::runtime_error("Ожидается непустой словарь запросов");
    for (auto& [name, spec] : scenarios.items()) {
        if (spec.is_object() && spec.contains("url")) spec = json(spec.at("url"));
        if (name.find_first_not_of(" \t\r\n") == string::npos || name.find('\0') != string::npos ||
            (mode == "import" && name.find('/') != string::npos) || !spec.is_string())
            throw std::runtime_error("Нужны название запроса и строка URL");
        const auto& url = spec.get_ref<const string&>();
        if (url.find_first_of(" \r\n\t") != string::npos || url.find('\0') != string::npos)
            throw std::runtime_error("Некорректный URL: " + name);
        if (local_test(url)) continue;
        const bool direct = platform.id == "yandex" && url.rfind(platform.prefix + "/", 0) == 0 &&
                            url.find_first_of("?#") == string::npos;
        const bool showcase = platform.id == "profi" && url.rfind(platform.prefix, 0) == 0 &&
                              url.find_first_of("?#") == string::npos;
        if ((!direct && !showcase && url != search_url(platform, name)) ||
            url.find("/../") != string::npos)
            throw std::runtime_error("Проверьте площадку, город и URL запроса: " + name);
    }
    return scenarios;
}

json context(const Platform& platform, const string& name, const string& url, const string& mode,
             const string& date) {
    return {{"query", name}, {"city", "Санкт-Петербург"}, {"platform", platform.title},
            {"platform_id", platform.id}, {"category", category}, {"source_url", url},
            {"source_kind", platform.id == "profi" ? "showcase" : "search"},
            {"round_date", date}, {"mode", mode}, {"status", "parse_error"},
            {"discovery_method", mode == "replay" ? "test_fixture" :
                mode == "single" ? "local_file" : platform.id == "2gis" ? "city_search_path" :
                url.find("?text=") != string::npos ? "city_category_text" : "direct_url"}};
}

// Сетевой этап не занимается извлечением карточек. Сохраняем и ответы с ошибками.
string download(json& meta, bool follow_redirects = true) {
    meta["user_agent"] = user_agent;
    meta["accept_language"] = "ru";
    meta["timeout_seconds"] = 30;
    meta["pause_seconds"] = 2;
    meta["status"] = "network_error";
    try {
        auto response = cpr::Get(cpr::Url{meta.at("source_url").get<string>()},
                                 cpr::Timeout{30000},
                                 cpr::Redirect{5L, follow_redirects, false, cpr::PostRedirectFlags::POST_ALL},
                                 cpr::Header{{"Accept-Language", "ru"}, {"User-Agent", user_agent}});
        meta["fetched_at"] = now_utc();
        meta["http_status"] = response.status_code;
        meta["final_url"] = response.url.str();
        if (response.error.code != cpr::ErrorCode::OK)
            meta["error"] = response.error.message;
        const auto location = response.header.find("location");
        if (response.url.str().find("/showcaptcha") != string::npos ||
            (location != response.header.end() && location->second.find("/showcaptcha") != string::npos))
            meta["status"] = "captcha";
        else if (response.status_code != 0 && response.status_code != 200)
            meta["status"] = "http_" + std::to_string(response.status_code);
        else if (response.status_code == 200 && !meta.contains("error"))
            meta["status"] = "parse_error";
        return std::move(response.text);
    } catch (const std::exception& e) {
        meta["error"] = e.what();
        meta["fetched_at"] = now_utc();
        return {};
    }
}

bool success(const json& result) {
    return result.at("status") == "ok" || result.at("status") == "empty";
}

bool blocked(const json& result) {
    return result.at("status") == "captcha" || result.at("status") == "http_429" ||
           result.at("status") == "http_403";
}

void extract(json& result, const string& html) {
    result["top5"] = json::array();
    result["ads"] = json::array();
    result.erase("unnamed_card_ranks");
    if (success(result) || result.at("status") == "parse_error") {
        result["status"] = "parse_error";
        result.erase("error");
    }
    try {
        if (result.at("status") != "network_error")
            extract_html(html, result.at("platform_id").get<string>(), result);
    } catch (const std::exception& e) {
        result["error"] = e.what();
    }
    if (!success(result)) {
        result["top5"].clear();
        result["ads"].clear();
        if (!result.contains("error")) result["error"] = result.at("status");
    }
    result["parsed_at"] = now_utc();
    result["storage_status"] = success(result) || result.at("status") == "parse_error"
                               ? result.at("status") : json("download_error");
}

// Только поля §7.1. В старых срезах короткие списки дополнялись null.
json parser_record(const json& result) {
    json top = json::array();
    if (!result.at("top5").is_array() || !result.at("ads").is_array())
        throw std::runtime_error("В результате нужны массивы top5 и ads");
    for (const auto& card : result.at("top5"))
        if (!card.is_null()) top.push_back(card);
    return {{"city", result.at("city")}, {"source_url", result.at("source_url")},
            {"parsed_at", result.at("parsed_at")}, {"status", result.at("status")},
            {"top5", std::move(top)}, {"ads", result.at("ads")}};
}

void save(const fs::path& dir, json& output, const json& result) {
    json entry = result;
    entry.erase("ads");
    entry.erase("top5");
    const auto log = dir / "downloads.jsonl";
    // Атомарная замена не оставляет оборванную строку при остановке процесса.
    string history = fs::exists(log) ? read_file(log) : "";
    if (!history.empty() && history.back() != '\n') history += '\n';
    history += entry.dump(-1, ' ', false, json::error_handler_t::replace) + "\n";
    write_atomic(log, history);
    output[result.at("query").get<string>()] = parser_record(result);
    write_json(dir / "result.json", output);
}

json history_from(const fs::path& dir, const Platform& platform, const string& mode) {
    json latest = json::object();
    const auto log = dir / "downloads.jsonl";
    if (!fs::exists(log)) return latest;
    std::ifstream in(log);
    for (string line; std::getline(in, line);) {
        auto entry = parse_json(line);
        const string query = entry.at("query");
        if (entry.at("platform") != platform.title || entry.value("platform_id", platform.id) != platform.id ||
            entry.value("mode", mode) != mode || entry.at("city") != "Санкт-Петербург" ||
            entry.value("round_date", dir.filename().string()) != dir.filename().string())
            throw std::runtime_error("Несовместимые условия сбора в " + log.string());
        entry["platform_id"] = platform.id;
        entry["mode"] = mode;
        latest[query] = std::move(entry);
    }
    if (!in.eof()) throw std::runtime_error("Не удалось прочитать " + log.string());
    return latest;
}

string checked_html(const fs::path& dir, const json& entry) {
    if (!entry.contains("raw_file")) {
        if (entry.at("status") == "network_error") return {};
        throw std::runtime_error("Нет пути к HTML в журнале: " + entry.at("query").get<string>());
    }
    const auto path = dir / "raw" / fs::path(entry.at("raw_file").get<string>()).filename();
    auto html = read_file(path);
    if ((success(entry) && html.empty()) ||
        (entry.contains("raw_bytes") && entry.at("raw_bytes") != html.size()) ||
        (entry.contains("raw_sha256") && entry.at("raw_sha256") != sha256(html)))
        throw std::runtime_error("Повреждён исходный HTML: " + path.string());
    return html;
}

// Журнал фиксируется раньше результата. Восстановление не обращается к сайту.
bool restore(const fs::path& dir, json& output, json& latest) {
    bool changed = false;
    bool stop = false;
    const auto pending = dir / "pending.json";
    if (fs::exists(pending)) {
        auto entry = parse_json(read_file(pending));
        const string name = entry.at("query");
        const auto raw = fs::path(entry.at("raw_file").get<string>());
        if (raw.parent_path() != dir / "raw")
            throw std::runtime_error("Неверный путь в pending.json");
        if (fs::exists(raw) && (!latest.contains(name) || latest.at(name).value("raw_file", "") != raw.string())) {
            extract(entry, checked_html(dir, entry));
            save(dir, output, entry);
            latest[name] = entry;
        }
        if (blocked(entry)) stop = true;
        fs::remove(pending);
    }
    for (auto& [name, entry] : latest.items()) {
        const auto html = checked_html(dir, entry);
        const bool current = output.contains(name) && output.at(name).at("parsed_at") == entry.at("parsed_at") &&
                             output.at(name).at("city") == entry.at("city") &&
                             output.at(name).at("status") == entry.at("status") &&
                             output.at(name).at("source_url") == entry.at("source_url");
        if (current) continue;
        changed = true;
        auto recovered = entry;
        extract(recovered, html);
        if (blocked(recovered)) stop = true;
        if (recovered.at("status") == entry.at("status")) {
            recovered["parsed_at"] = entry.at("parsed_at");
            output[name] = parser_record(recovered);
        } else {
            save(dir, output, recovered);
            entry = std::move(recovered);
        }
    }
    if (changed) write_json(dir / "result.json", output);
    return stop;
}

int batch(const Platform& platform, const fs::path& config, const string& mode,
          const fs::path& source = {}, const string& captured_on = {}, unsigned daily_limit = 0) {
    const auto scenarios = scenarios_from(config, platform, mode);
    const auto date = captured_on.empty() ? now_utc().substr(0, 10) : captured_on;
    const auto dir = fs::path(mode == "replay" ? "replays" : "snapshots") / platform.id / date;
    fs::create_directories(dir / "raw");
    const SnapshotLock lock(dir);
    const auto file = dir / "result.json";
    json output = fs::exists(file) ? parse_json(read_file(file)) : json::object();
    if (!output.is_object()) throw std::runtime_error("Некорректный result.json");
    auto latest = history_from(dir, platform, mode);
    const auto pending = dir / "pending.json";
    const auto quota = dir / "daily-requests.json";
    unsigned used = 0;
    if (fs::exists(quota)) {
        if (!daily_limit) throw std::runtime_error("Для этого среза укажите --daily-limit");
        used = parse_json(read_file(quota)).get<unsigned>();
    } else if (daily_limit && (!latest.empty() || fs::exists(pending))) {
        throw std::runtime_error("Для существующего среза без счётчика дневной расход неизвестен");
    }

    if (daily_limit) {
        for (const auto& entry : latest) {
            if (blocked(entry)) throw std::runtime_error("Доступ площадки ограничен, сбор остановлен");
        }
    }

    // Проверяем весь план до первого запроса, даже если изменился только последний URL.
    for (const auto& [name, url] : scenarios.items()) {
        if ((latest.contains(name) && latest.at(name).at("source_url") != url) ||
            (output.contains(name) && output.at(name).at("source_url") != url))
            throw std::runtime_error("Изменился URL для запроса: " + name);
    }
    if (fs::exists(pending)) {
        const auto entry = parse_json(read_file(pending));
        const string name = entry.at("query");
        if (entry.at("mode") != mode || entry.at("platform_id") != platform.id || entry.at("round_date") != date ||
            (scenarios.contains(name) && scenarios.at(name) != entry.at("source_url")))
            throw std::runtime_error("Условия сбора не совпадают с незавершённым запросом");
    }
    bool changed = false;
    for (auto& [name, result] : output.items()) {
        if (!latest.contains(name)) throw std::runtime_error("Нет записи в журнале: " + name);
        auto record = parser_record(result);
        if (record != result) {
            result = std::move(record);
            changed = true;
        }
    }
    if (changed) {
        fs::copy_file(file, dir / "result.legacy.json", fs::copy_options::skip_existing);
        write_json(file, output);
    }
    if (restore(dir, output, latest) && mode == "online") {
        std::cerr << "Восстановлен ответ с блокировкой, сбор остановлен\n";
        return 1;
    }

    bool requested = false, failed = false;
    unsigned number = 0;
    for (const auto& [name, url] : scenarios.items()) {
        if (output.contains(name) && success(output.at(name))) {
            std::cout << name << ": уже собрано\n";
            continue;
        }
        json result = context(platform, name, url.get<string>(), mode, date);
        if (latest.contains(name) && latest.at(name).at("status") == "parse_error") {
            // После исправления извлечения используем тот же ответ и время загрузки.
            result = latest.at(name);
            extract(result, checked_html(dir, result));
            if (result.at("status") != "parse_error" ||
                result.value("error", "") != latest.at(name).value("error", "")) {
                result["reparsed"] = true;
                save(dir, output, result);
            }
        } else {
            string html;
            if (mode == "online") {
                if (daily_limit && used >= daily_limit) {
                    std::cerr << "Достигнут дневной лимит: " << used << '\n';
                    return 1;
                }
                if (requested || used) std::this_thread::sleep_for(std::chrono::seconds(2));
                if (daily_limit) {
                    if (now_utc().substr(0, 10) != date) {
                        std::cerr << "День UTC закончился, запустите новую партию\n";
                        return 1;
                    }
                    // Резервируем попытку до обращения к серверу. Обрыв расходует слот.
                    write_json(quota, ++used);
                }
                requested = true;
                html = download(result, !daily_limit);
            } else {
                const auto input = mode == "import" ? source / (name + ".html") : source;
                if (mode == "import" && !fs::is_regular_file(input)) {
                    std::cerr << "Нет файла для импорта: " << input << '\n';
                    failed = true;
                    continue;
                }
                html = read_file(input);
                result["input_file"] = input.string();
                if (mode == "import") result["date_source"] = captured_on.empty() ? "import" : "capture";
            }
            if (!html.empty() || result.at("status") != "network_error") {
                fs::path raw;
                do {
                    raw = dir / "raw" / (std::to_string(++number) + ".html");
                } while (fs::exists(raw));
                result["raw_file"] = raw.string();
                result["raw_bytes"] = html.size();
                result["raw_sha256"] = sha256(html);
                write_json(pending, result);
                write_atomic(raw, html);
            }
            extract(result, html);
            save(dir, output, result);
            if (result.contains("raw_file")) fs::remove(pending);
        }
        std::cout << name << ": " << result.at("status").get<string>() << std::endl;
        if (!success(result)) failed = true;
        if (mode == "online" && blocked(result)) break;
    }
    return failed ? 1 : 0;
}

int single(const Platform& platform, const fs::path& input) {
    const auto date = now_utc().substr(0, 10);
    const auto dir = fs::path("single") / platform.id / date;
    fs::create_directories(dir);
    const SnapshotLock lock(dir);
    const bool online = input.empty();
    const string name = online ? "Услуги сантехника" : input.filename().string();
    auto result = context(platform, name, online ? search_url(platform, name) : "file://" + fs::absolute(input).string(),
                          online ? "online" : "single", date);
    string html;
    if (online) {
        html = download(result);
        if (!html.empty() || result.at("status") != "network_error") {
            unsigned number = 0;
            fs::path file;
            do {
                file = dir / ("page-" + std::to_string(++number) + ".html");
            } while (fs::exists(file));
            write_atomic(file, html);
            result["raw_file"] = file.string();
        }
    } else {
        result["raw_file"] = input.string();
        try {
            html = read_file(input);
        } catch (const std::exception& e) {
            result["error"] = e.what();
            result["top5"] = result["ads"] = json::array();
            result["parsed_at"] = now_utc();
            json output = json::object();
            save(dir, output, result);
            return 1;
        }
    }
    extract(result, html);
    json output = json::object();
    save(dir, output, result);
    std::cout << (dir / "result.json") << ": " << result.at("status").get<string>() << '\n';
    return success(result) ? 0 : 1;
}

int main(int argc, char** argv) {
    try {
        const Platform* platform = &yandex;
        if (argc > 1 && (string(argv[1]) == "--profi" || string(argv[1]) == "--2gis")) {
            platform = string(argv[1]) == "--profi" ? &profi : &gis;
            ++argv;
            --argc;
        }
        const string command = argc > 1 ? argv[1] : "";
        if (platform == &gis && (argc == 1 || command == "--batch"))
            throw std::runtime_error("2ГИС: используйте разрешённые локальные HTML и --import");
        if (argc == 3 && command == "--batch") return batch(*platform, argv[2], "online");
        if (argc == 5 && command == "--batch" && string(argv[3]) == "--daily-limit") {
            const string limit = argv[4];
            if (limit.empty() || limit.find_first_not_of("0123456789") != string::npos)
                throw std::runtime_error("--daily-limit: ожидается положительное целое число");
            const auto value = std::stoul(limit);
            if (value == 0 || value > UINT_MAX)
                throw std::runtime_error("--daily-limit: число вне диапазона");
            return batch(*platform, argv[2], "online", {}, {}, static_cast<unsigned>(value));
        }
        if (argc == 4 && command == "--replay" && *argv[3]) return batch(*platform, argv[2], "replay", argv[3]);
        if (command == "--import" && (argc == 4 || (argc == 6 && string(argv[4]) == "--captured-on")) && *argv[3])
            return batch(*platform, argv[2], "import", argv[3], argc == 6 ? capture_date(argv[5]) : "");
        if (argc == 1 || (argc == 2 && !command.empty() && command.rfind("--", 0) != 0))
            return single(*platform, command);
        throw std::runtime_error("Запуск: parser [--profi | --2gis] "
                                 "[page.html | --batch config.json [--daily-limit N] | "
                                 "--import config.json каталог [--captured-on YYYY-MM-DD] | --replay config.json page.html]");
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
