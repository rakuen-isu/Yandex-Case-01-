#include <libxml/HTMLparser.h>
#include <libxml/xpath.h>
#include <nlohmann/json.hpp>

#include <cpr/cpr.h>
#include <ctime>
#include <fstream>
#include <iomanip>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

using nlohmann::json;
using std::string;

const string site = "https://uslugi.yandex.ru";
const string url = site + "/2-saint-petersburg/category/remont-i-ustanovka-tehniki/"
                          "stiralnyie-mashinyi/remont-stiralnoj-mashinyi--4023";

// XPath выбирает элементы HTML относительно текущего узла.
std::vector<xmlNode*> find_nodes(xmlNode* root, const char* path) {
    auto* context = xmlXPathNewContext(root->doc);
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
    string text = reinterpret_cast<const char*>(value);
    xmlFree(value);
    return text;
}

json parse_cards(xmlNode* root) {
    auto cards = find_nodes(root, "//div[contains(concat(' ',normalize-space(@class),' '),' WorkerCard ')]");
    json top5 = json::array();
    json ads = json::array();
    if (cards.empty() && find_nodes(root, "//text()[normalize-space()='Ничего не найдено' or "
                                         "normalize-space()='Исполнители не найдены']").empty())
        throw std::runtime_error("Не удалось распознать выдачу");

    int position = 0;
    for (auto* card : cards) {
        ++position;
        auto links = find_nodes(card, ".//a[starts-with(@href,'/profile/') and @aria-label]");
        if (links.empty())
            throw std::runtime_error("Нет ссылки на профиль в карточке " + std::to_string(position));

        string text;
        bool is_ad = !find_nodes(card, ".//*[contains(@class,'advert') or contains(@class,'sponsor')]").empty();
        for (auto* part : find_nodes(card, ".//text()[not(ancestor::script or ancestor::style)]")) {
            std::istringstream words(reinterpret_cast<const char*>(part->content));
            string word;
            bool first = true;
            while (words >> word) {
                if (first && (word == "Реклама" || word == "реклама"))
                    is_ad = true;
                first = false;
                if (!text.empty()) text += ' ';
                text += word;
            }
        }

        json item = {{"source_rank", position}, {"name", attribute(links.front(), "aria-label")},
                     {"profile_url", site + attribute(links.front(), "href")}, {"raw_text", text}};
        if (is_ad) ads.push_back(item);
        else top5.push_back(item);
        if (top5.size() == 5) break;
    }
    while (top5.size() < 5) top5.push_back(nullptr);
    return {{"status", cards.empty() ? "empty" : "ok"}, {"top5", top5}, {"ads", ads}};
}

int main(int argc, char** argv) {
    if (argc > 2) {
        std::cerr << "Запуск: ./parser [page.html]\n";
        return 1;
    }
    const char* file = argc == 2 ? argv[1] : "page.html";
    if (argc == 1) {
        auto response = cpr::Get(cpr::Url{url}, cpr::Timeout{30000},
                                 cpr::Header{{"Accept-Language", "ru"},
                                             {"User-Agent", "ITMO-Search-Pilot/1.0"}});
        if (response.error.code != cpr::ErrorCode::OK) {
            std::cerr << "Ошибка загрузки: " << response.error.message << '\n';
            return 1;
        }
        if (response.status_code != 200) {
            std::cerr << "Сайт вернул HTTP " << response.status_code << '\n';
            return 1;
        }
        std::ofstream page(file, std::ios::binary);
        page << response.text;
        page.close();
        if (!page) {
            std::cerr << "Не удалось записать page.html\n";
            return 1;
        }
    }

    auto* doc = htmlReadFile(file, "UTF-8", HTML_PARSE_NOERROR | HTML_PARSE_NOWARNING | HTML_PARSE_NONET);
    if (!doc || !xmlDocGetRootElement(doc)) {
        xmlFreeDoc(doc);
        std::cerr << "Не удалось прочитать HTML\n";
        return 1;
    }
    try {
        json result = parse_cards(xmlDocGetRootElement(doc));
        result["city"] = "Санкт-Петербург";
        result["source_url"] = url;
        auto now = std::time(nullptr);
        std::ostringstream date;
        date << std::put_time(std::gmtime(&now), "%Y-%m-%dT%H:%M:%SZ");
        result["parsed_at"] = date.str();

        json output;
        output["ремонт стиральной машины"] = result;
        std::ofstream out("result.json");
        out.exceptions(std::ios::failbit | std::ios::badbit);
        out << output.dump(2) << '\n';
        out.close();
    } catch (const std::exception& error) {
        xmlFreeDoc(doc);
        std::cerr << error.what() << '\n';
        return 1;
    }
    xmlFreeDoc(doc);
    std::cout << "Готово: result.json\n";
}
