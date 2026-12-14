#include <cpr/cpr.h>
#include <libxml/HTMLparser.h>
#include <libxml/xpath.h>
#include <nlohmann/json.hpp>

#include <chrono>
#include <climits>
#include <ctime>
#include <filesystem>
#include <fstream>
#include <iostream>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <thread>
#include <utility>
#include <vector>

using nlohmann::json;
using std::string;
namespace fs = std::filesystem;

const string site = "https://uslugi.yandex.ru";
const string url = site + "/2-saint-petersburg/category/remont-i-ustanovka-tehniki/"
                          "stiralnyie-mashinyi/remont-stiralnoj-mashinyi--4023";
const string default_query = "ремонт стиральной машины";

string now_utc() {
    const auto now = std::time(nullptr);
    const auto* utc = std::gmtime(&now);
    char buf[21];
    if (!utc || !std::strftime(buf, sizeof buf, "%Y-%m-%dT%H:%M:%SZ", utc))
        throw std::runtime_error("Не удалось определить время UTC");
    return buf;
}

std::vector<xmlNode*> find_nodes(xmlNode* root, const char* path) {
    std::unique_ptr<xmlXPathContext, decltype(&xmlXPathFreeContext)> ctx(
        xmlXPathNewContext(root->doc), xmlXPathFreeContext);
    if (!ctx) throw std::runtime_error("Не удалось создать контекст XPath");
    ctx->node = root;
    std::unique_ptr<xmlXPathObject, decltype(&xmlXPathFreeObject)> result(
        xmlXPathEvalExpression(BAD_CAST path, ctx.get()), xmlXPathFreeObject);
    if (!result || result->type != XPATH_NODESET)
        throw std::runtime_error("Ошибка XPath");
    const auto* nodes = result->nodesetval;
    if (!nodes || nodes->nodeNr == 0) return {};
    return {nodes->nodeTab, nodes->nodeTab + nodes->nodeNr};
}

string attribute(xmlNode* node, const char* name) {
    std::unique_ptr<xmlChar, xmlFreeFunc> value(xmlGetProp(node, BAD_CAST name), xmlFree);
    return value ? reinterpret_cast<const char*>(value.get()) : "";
}

bool captcha(xmlNode* root) {
    return !find_nodes(root,
        "//form[contains(@action,'captcha')] | "
        "//*[contains(@class,'SmartCaptcha') or contains(@class,'CheckboxCaptcha') "
        "or contains(@class,'smart-captcha') or @id='captcha'] | "
        "//text()[not(ancestor::script or ancestor::style) and "
        "(contains(.,'Подтвердите, что вы не робот') or contains(.,'Вы не робот?') or "
        "contains(.,'Вы робот?') or normalize-space()='SmartCaptcha')]").empty();
}

bool ad_label(std::string_view word) {
    for (std::string_view label : {"Реклама", "реклама", "РЕКЛАМА"}) {
        if (word.rfind(label, 0) != 0) continue;
        const auto suffix = word.substr(label.size());
        return suffix.empty() || suffix == "," || suffix == "." || suffix == ":" ||
               suffix == "·" || suffix == "•" || suffix == "—";
    }
    return false;
}

void parse_cards(xmlNode* root, json& result) {
    const auto cards = find_nodes(root,
        "//*[@class and contains(concat(' ',normalize-space(@class),' '),' WorkerCard ') "
        "and not(ancestor::template)]");
    if (cards.empty() && find_nodes(root,
        "//text()[not(ancestor::script or ancestor::style) and "
        "(normalize-space()='Ничего не найдено' or "
        "normalize-space()='Исполнители не найдены')]").empty())
        throw std::runtime_error("Не удалось распознать выдачу");

    json top = json::array(), ads = json::array();
    int rank = 0;
    for (auto* card : cards) {
        ++rank;
        bool ad = !find_nodes(card,
            "descendant-or-self::*[contains(translate(@class,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'advert') or "
            "contains(translate(@class,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','abcdefghijklmnopqrstuvwxyz'),'sponsor') or @aria-label='Реклама' or "
            "@data-ad='true']").empty();
        string text;
        for (auto* part : find_nodes(card, ".//text()[not(ancestor::script or ancestor::style)]")) {
            if (!part->content) continue;
            std::istringstream words(reinterpret_cast<const char*>(part->content));
            bool first = true;
            for (string word; words >> word; first = false) {
                if (first && ad_label(word)) ad = true;
                if (!text.empty()) text += ' ';
                text += word;
            }
        }
        // Реклама может находиться и ниже пятого органического результата.
        if (!ad && top.size() == 5) continue;
        const auto links = find_nodes(card,
            "(.//a[normalize-space(@aria-label) and (starts-with(@href,'/profile/') or "
            "starts-with(@href,'https://uslugi.yandex.ru/profile/'))])[1]");
        if (links.empty())
            throw std::runtime_error("Нет ссылки на профиль в карточке " + std::to_string(rank));
        auto* link = links.front();
        string href = attribute(link, "href");
        if (href.empty()) throw std::runtime_error("Пустая ссылка на профиль");
        if (href.front() == '/') href.insert(0, site);
        auto& item = (ad ? ads : top).emplace_back();
        item["source_rank"] = rank;
        item["name"] = attribute(link, "aria-label");
        item["profile_url"] = std::move(href);
        item["raw_text"] = std::move(text);
    }
    while (top.size() < 5) top.push_back(nullptr);
    result["top5"] = std::move(top);
    result["ads"] = std::move(ads);
    result["status"] = cards.empty() ? "empty" : "ok";
}

void write_file(const fs::path& path, const string& data, bool append = false) {
    std::ofstream out(path, std::ios::binary | (append ? std::ios::app : std::ios::trunc));
    out.exceptions(std::ios::failbit | std::ios::badbit);
    out << data;
    out.close();
}

json read_json(const fs::path& path) {
    std::ifstream in(path);
    if (!in) throw std::runtime_error("Не удалось открыть " + path.string());
    return json::parse(in);
}

cpr::Response download(const string& address) {
    return cpr::Get(cpr::Url{address}, cpr::Timeout{30000}, cpr::Redirect{5L},
                    cpr::Header{{"Accept-Language", "ru"}, {"User-Agent", "ITMO-Search-Pilot/1.0"}});
}

json collect(const string& address, const fs::path& file, bool online) {
    json result = {{"city", "Санкт-Петербург"}, {"platform", "Яндекс Исполнители"},
                   {"source_url", address}, {"status", "parse_error"},
                   {"top5", json::array()}, {"ads", json::array()}};
    try {
        string html;
        if (online) {
            result["status"] = "network_error";
            auto response = download(address);
            result["fetched_at"] = now_utc();
            result["http_status"] = response.status_code;
            result["final_url"] = response.url.str();
            if (response.error.code != cpr::ErrorCode::OK)
                throw std::runtime_error(response.error.message);
            if (response.url.str().find("/showcaptcha") != string::npos)
                result["status"] = "captcha";
            else if (response.status_code != 200)
                result["status"] = "http_" + std::to_string(response.status_code);
            else
                result["status"] = "parse_error";
            html = std::move(response.text);
            write_file(file, html);
            result["raw_file"] = file.string();
        } else {
            result["raw_file"] = file.string();
            const auto size = fs::file_size(file);
            if (size > INT_MAX) throw std::runtime_error("Слишком большой HTML");
            html.resize(size);
            std::ifstream input(file, std::ios::binary);
            if (!input.read(html.data(), static_cast<std::streamsize>(size)))
                throw std::runtime_error("Не удалось прочитать " + file.string());
        }

        if (html.size() > INT_MAX) throw std::runtime_error("Слишком большой HTML");
        const int flags = HTML_PARSE_NOERROR | HTML_PARSE_NOWARNING | HTML_PARSE_NONET;
        std::unique_ptr<xmlDoc, decltype(&xmlFreeDoc)> doc(
            htmlReadMemory(html.data(), static_cast<int>(html.size()), nullptr, "UTF-8", flags),
            xmlFreeDoc);
        auto* root = doc ? xmlDocGetRootElement(doc.get()) : nullptr;
        if (root && captcha(root)) result["status"] = "captcha";
        if (result["status"] == "parse_error") {
            if (!root) throw std::runtime_error("Не удалось прочитать HTML");
            parse_cards(root, result);
        }
    } catch (const std::exception& e) {
        result["error"] = e.what();
    }
    result["parsed_at"] = now_utc();
    return result;
}

bool success(const json& result) {
    return result.is_object() && result.contains("status") &&
           (result.at("status") == "ok" || result.at("status") == "empty");
}

void save(const fs::path& dir, const json& output, const string& name) {
    // Сохраняем срез до журнала, чтобы сбой записи лога не потерял результат.
    const auto tmp = dir / "result.json.tmp";
    write_file(tmp, output.dump(2, ' ', false, json::error_handler_t::replace) + "\n");
    fs::rename(tmp, dir / "result.json");
    json entry = {{"query", name}};
    for (const auto& [key, value] : output.at(name).items())
        if (key != "ads" && key != "top5") entry[key] = value;
    write_file(dir / "downloads.jsonl",
               entry.dump(-1, ' ', false, json::error_handler_t::replace) + "\n", true);
}

int batch(const fs::path& path) {
    auto scenarios = read_json(path);
    if (!scenarios.is_object() || scenarios.empty())
        throw std::runtime_error("Ожидается непустой словарь запросов");
    for (auto& [name, spec] : scenarios.items()) {
        if (spec.is_object() && spec.contains("url")) spec = json(spec.at("url"));
        if (name.find_first_not_of(" \t\r\n") == string::npos || !spec.is_string())
            throw std::runtime_error("Ожидаются название запроса и строка URL");
        const auto& address = spec.get_ref<const string&>();
        const bool http = address.rfind("http://", 0) == 0;
        const size_t host = http ? 7 : 8;
        if ((!http && address.rfind("https://", 0) != 0) || address.size() <= host ||
            address.find_first_of("/?#", host) == host ||
            address.find_first_of(" \r\n\t") != string::npos || address.find('\0') != string::npos)
            throw std::runtime_error("Некорректный HTTP(S) URL для " + name);
    }

    const auto dir = fs::path("snapshots") / now_utc().substr(0, 10);
    fs::create_directories(dir / "raw");
    const auto file = dir / "result.json";
    json output = fs::exists(file) ? read_json(file) : json::object();
    if (!output.is_object()) throw std::runtime_error("Некорректный result.json");
    bool requested = false, failed = false;
    unsigned number = 0;
    for (const auto& [name, spec] : scenarios.items()) {
        const auto& address = spec.get_ref<const string&>();
        if (output.contains(name) && success(output.at(name))) {
            if (output.at(name).at("source_url") != address)
                throw std::runtime_error("Изменился URL для готового запроса: " + name);
            std::cout << name << ": уже собрано\n";
            continue;
        }
        if (requested) std::this_thread::sleep_for(std::chrono::seconds(2));
        fs::path raw;
        do {
            raw = dir / "raw" / (std::to_string(++number) + ".html");
        } while (fs::exists(raw));
        requested = true;
        auto& result = output[name];
        result = collect(address, raw, true);
        save(dir, output, name);
        const auto& status = result.at("status").get_ref<const string&>();
        std::cout << name << ": " << status << '\n';
        if (!success(result)) failed = true;
        if (status == "captcha" || status == "http_429" || status == "http_403") break;
    }
    return failed ? 1 : 0;
}

int main(int argc, char** argv) {
    try {
        if (argc == 3 && string(argv[1]) == "--batch") return batch(argv[2]);
        if (argc > 2 || (argc == 2 && string(argv[1]) == "--batch"))
            throw std::runtime_error("Запуск: ./parser [page.html] или ./parser --batch scenarios.json");
        const fs::path file = argc == 2 ? argv[1] : "page.html";
        json output;
        auto& result = output[default_query];
        result = collect(url, file, argc == 1);
        save(".", output, default_query);
        std::cout << "result.json: " << result.at("status").get_ref<const string&>() << '\n';
        return success(result) ? 0 : 1;
    } catch (const std::exception& e) {
        std::cerr << e.what() << '\n';
        return 1;
    }
}
