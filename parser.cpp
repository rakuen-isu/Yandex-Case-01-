#include <libxml/HTMLparser.h>
#include <libxml/xpath.h>
#include <libxml/uri.h>
#include <nlohmann/json.hpp>

#include <cpr/cpr.h>
#include <ctime>
#include <chrono>
#include <filesystem>
#include <memory>
#include <stdexcept>
#include <thread>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

using nlohmann::json;
using std::string;
namespace fs = std::filesystem;

const string site = "https://uslugi.yandex.ru";
const string url = site + "/2-saint-petersburg/category/remont-i-ustanovka-tehniki/"
                          "stiralnyie-mashinyi/remont-stiralnoj-mashinyi--4023";

// XPath выбирает элементы HTML относительно текущего узла.
std::vector<xmlNode*> find_nodes(xmlNode* root, const char* path) {
    auto* context = xmlXPathNewContext(root->doc);
    if (!context) throw std::runtime_error("Не удалось создать XPath context");
    context->node = root;
    auto* result = xmlXPathEvalExpression(BAD_CAST path, context);
    std::vector<xmlNode*> nodes;
    if (result && result->nodesetval) {
        auto* set = result->nodesetval;
        for (int i = 0; i < set->nodeNr; ++i)
            nodes.push_back(set->nodeTab[i]);
    }
    xmlXPathFreeObject(result);
    xmlXPathFreeContext(context);
    return nodes;
}

string attribute(xmlNode* node, const char* name) {
    xmlChar* value = xmlGetProp(node, BAD_CAST name);
    if (!value) return "";
    string text = reinterpret_cast<const char*>(value);
    xmlFree(value);
    return text;
}

string profile_url(const string& base_url, const string& href) {
    auto* value = xmlBuildURI(BAD_CAST href.c_str(), BAD_CAST base_url.c_str());
    if (!value) throw std::runtime_error("Некорректная ссылка на профиль");
    string result = reinterpret_cast<const char*>(value);
    xmlFree(value);
    return result;
}

bool ad_word(const string& word) {
    for (const string& label : {string("Реклама"), string("реклама"), string("РЕКЛАМА")}) {
        if (word == label) return true;
        if (word.compare(0, label.size(), label) == 0) {
            string suffix = word.substr(label.size());
            if (suffix == "," || suffix == "." || suffix == ":" ||
                suffix == "·" || suffix == "•" || suffix == "—")
                return true;
        }
    }
    return false;
}

json parse_cards(xmlNode* root, const string& source_url) {
    auto cards = find_nodes(root, "//div[contains(concat(' ',normalize-space(@class),' '),' WorkerCard ')]");
    json top5 = json::array();
    json ads = json::array();
    if (cards.empty()) {
        auto captcha = find_nodes(root,
            "//form[contains(@action,'captcha')] | "
            "//*[contains(@class,'SmartCaptcha') or contains(@class,'CheckboxCaptcha')] | "
            "//text()[not(ancestor::script or ancestor::style) and "
            "(contains(.,'Подтвердите, что вы не робот') or contains(.,'Вы не робот?') or "
            "contains(.,'Вы робот?') or contains(.,'SmartCaptcha'))]");
        if (!captcha.empty())
            return {{"status", "captcha"}, {"top5", top5}, {"ads", ads}};
        if (find_nodes(root, "//text()[not(ancestor::script or ancestor::style) and "
                             "(normalize-space()='Ничего не найдено' or "
                             "normalize-space()='Исполнители не найдены')]").empty())
            throw std::runtime_error("Не удалось распознать выдачу");
    }

    int position = 0;
    for (auto* card : cards) {
        ++position;
        auto links = find_nodes(card, ".//a[starts-with(@href,'/profile/') and @aria-label]");
        if (links.empty())
            throw std::runtime_error("Нет ссылки на профиль в карточке " + std::to_string(position));

        string text;
        bool is_ad = !find_nodes(card, "descendant-or-self::*[contains(translate(@class,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'advert') or contains(translate(@class,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'sponsor')]").empty();
        for (auto* part : find_nodes(card, ".//text()[not(ancestor::script or ancestor::style)]")) {
            std::istringstream words(reinterpret_cast<const char*>(part->content));
            string word;
            bool first = true;
            while (words >> word) {
                if (first && ad_word(word))
                    is_ad = true;
                first = false;
                if (!text.empty()) text += ' ';
                text += word;
            }
        }

        json item = {{"source_rank", position}, {"name", attribute(links.front(), "aria-label")},
                     {"profile_url", profile_url(source_url, attribute(links.front(), "href"))}, {"raw_text", text}};
        if (is_ad) ads.push_back(item);
        else top5.push_back(item);
        if (top5.size() == 5) break;
    }
    return {{"status", cards.empty() ? "empty" : "ok"}, {"top5", top5}, {"ads", ads}};
}

string now_utc() {
    auto now = std::time(nullptr);
    std::ostringstream date;
    date << std::put_time(std::gmtime(&now), "%Y-%m-%dT%H:%M:%SZ");
    return date.str();
}

void write_file(const fs::path& path, const string& text) {
    std::ofstream out(path, std::ios::binary);
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out << text;
    out.close();
}

json read_json(const fs::path& path) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("Не удалось открыть " + path.string());
    return json::parse(in);
}

// Сначала записываем временный файл, затем заменяем result.json.
void save_result(const fs::path& path, const json& output) {
    fs::path temp = path;
    temp += ".tmp";
    write_file(temp, output.dump(2) + "\n");
    fs::rename(temp, path);
}

json collect(const string& source_url, const fs::path& raw_file, bool download) {
    json result = {{"city", "Санкт-Петербург"}, {"platform", "Яндекс Исполнители"},
                   {"source_url", source_url}, {"parsed_at", now_utc()},
                   {"status", "parse_error"}, {"top5", json::array()}, {"ads", json::array()}};
    if (download) {
        auto response = cpr::Get(cpr::Url{source_url}, cpr::Timeout{30000},
                                 cpr::Header{{"Accept-Language", "ru"},
                                             {"User-Agent", "ITMO-Search-Pilot/1.0"}});
        result["fetched_at"] = now_utc();
        result["http_status"] = response.status_code;
        result["final_url"] = response.url.str();
        if (response.error.code != cpr::ErrorCode::OK) {
            result["status"] = "network_error";
            result["error"] = response.error.message;
            return result;
        }
        write_file(raw_file, response.text);
        result["raw_file"] = raw_file.string();
        if (response.status_code != 200) {
            result["status"] = "http_" + std::to_string(response.status_code);
            return result;
        }
    } else {
        result["raw_file"] = raw_file.string();
    }

    std::unique_ptr<xmlDoc, decltype(&xmlFreeDoc)> doc(
        htmlReadFile(raw_file.c_str(), "UTF-8",
                     HTML_PARSE_NOERROR | HTML_PARSE_NOWARNING | HTML_PARSE_NONET),
        xmlFreeDoc);
    if (!doc || !xmlDocGetRootElement(doc.get())) {
        result["error"] = "Не удалось прочитать HTML";
        return result;
    }
    try {
        json parsed = parse_cards(xmlDocGetRootElement(doc.get()), source_url);
        result.update(parsed);
    } catch (const std::exception& error) {
        result["error"] = error.what();
    }
    result["parsed_at"] = now_utc();
    return result;
}

bool success(const json& result) {
    return result["status"] == "ok" || result["status"] == "empty";
}

// Формат исходной выдачи из раздела 7.1 методики.
json parser_record(const json& result) {
    json top5 = json::array();
    // Поддерживаем и старые снимки, в которых пустые позиции содержали null.
    for (const auto& card : result.at("top5")) {
        if (!card.is_null()) top5.push_back(card);
    }
    return {
        {"city", result.at("city")},
        {"source_url", result.at("source_url")},
        {"parsed_at", result.at("parsed_at")},
        {"status", result.at("status")},
        {"top5", top5},
        {"ads", result.at("ads")}
    };
}

void log_result(const fs::path& path, const string& query, const json& result) {
    json entry = result;
    entry.erase("top5");
    entry.erase("ads");
    entry["query"] = query;
    std::ofstream out(path, std::ios::app);
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out << entry.dump() << '\n';
    out.close();
}

int batch(const fs::path& scenarios_file) {
    json scenarios = read_json(scenarios_file);
    if (!scenarios.is_object() || scenarios.empty())
        throw std::runtime_error("Ожидается непустой словарь запрос -> URL");
    for (const auto& [query, address] : scenarios.items()) {
        if (query.empty() || !address.is_string() || address.get<string>().empty())
            throw std::runtime_error("У каждого запроса должен быть URL");
    }

    // Каждый день — отдельный срез. Существующий срез можно продолжить.
    fs::path directory = fs::path("snapshots") / now_utc().substr(0, 10);
    fs::create_directories(directory / "raw");
    fs::path result_file = directory / "result.json";
    json output = fs::exists(result_file) ? read_json(result_file) : json::object();
    if (!output.is_object()) throw std::runtime_error("Некорректный result.json");
    // Старые выдачи также приводим к формату раздела 7.1.
    bool changed = false;
    for (auto& [query, result] : output.items()) {
        json record = parser_record(result);
        if (record != result) {
            result = record;
            changed = true;
        }
    }
    if (changed) save_result(result_file, output);

    int raw_number = 1;
    bool requested = false;
    for (const auto& [query, address] : scenarios.items()) {
        string source_url = address.get<string>();
        if (output.contains(query) && success(output.at(query))) {
            if (output.at(query).at("source_url") != source_url)
                throw std::runtime_error("Изменился URL для готового запроса: " + query);
            std::cout << query << ": уже собрано\n";
            continue;
        }
        if (requested) std::this_thread::sleep_for(std::chrono::seconds(2));
        fs::path raw_file;
        do {
            raw_file = directory / "raw" / (std::to_string(raw_number++) + ".html");
        } while (fs::exists(raw_file));
        json result = collect(source_url, raw_file, true);
        requested = true;
        log_result(directory / "downloads.jsonl", query, result);
        output[query] = parser_record(result);
        save_result(result_file, output);
        std::cout << query << ": " << result["status"].get<string>() << '\n';
    }
    return 0;
}

int main(int argc, char** argv) {
    try {
        if (argc == 3 && string(argv[1]) == "--batch") return batch(argv[2]);
        if (argc > 2 || (argc == 2 && string(argv[1]) == "--batch")) {
            std::cerr << "Запуск: ./parser [page.html] или ./parser --batch scenarios.json\n";
            return 1;
        }
        fs::path file = argc == 2 ? argv[1] : "page.html";
        string query = "ремонт стиральной машины";
        json result = collect(url, file, argc == 1);
        log_result("downloads.jsonl", query, result);
        save_result("result.json", json{{query, parser_record(result)}});
        std::cout << "result.json: " << result["status"].get<string>() << '\n';
        return success(result) ? 0 : 1;
    } catch (const std::exception& error) {
        std::cerr << error.what() << '\n';
        return 1;
    }
}
