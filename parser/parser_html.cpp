#include <libxml/HTMLparser.h>
#include <libxml/tree.h>
#include <libxml/xmlmemory.h>
#include <libxml/xmlstring.h>
#include <libxml/xpath.h>
#include <nlohmann/json.hpp>

#include <algorithm>
#include <cctype>
#include <climits>
#include <cstddef>
#include <memory>
#include <sstream>
#include <stdexcept>
#include <string>
#include <string_view>
#include <utility>
#include <vector>

using nlohmann::json;
using std::string;

namespace {

std::vector<xmlNode*> find_nodes(xmlNode* root, const char* path) {
    std::unique_ptr<xmlXPathContext, decltype(&xmlXPathFreeContext)> context(xmlXPathNewContext(root->doc),
                                                                             xmlXPathFreeContext);
    if (!context) throw std::runtime_error("Не удалось создать контекст XPath");
    context->node = root;
    std::unique_ptr<xmlXPathObject, decltype(&xmlXPathFreeObject)> result(
        xmlXPathEvalExpression(BAD_CAST path, context.get()), xmlXPathFreeObject);
    if (!result || result->type != XPATH_NODESET) throw std::runtime_error("Ошибка XPath");
    const auto* nodes = result->nodesetval;
    if (!nodes || nodes->nodeNr == 0) return {};
    return {nodes->nodeTab, nodes->nodeTab + nodes->nodeNr};
}

string attribute(xmlNode* node, const char* name) {
    std::unique_ptr<xmlChar, xmlFreeFunc> value(xmlGetProp(node, BAD_CAST name), xmlFree);
    return value ? reinterpret_cast<const char*>(value.get()) : "";
}

void remove_hidden(xmlNode* node) {
    for (auto* child = node->children; child;) {
        auto* current = child;
        child = current->next;
        if (current->type != XML_ELEMENT_NODE) continue;
        const std::string_view tag(reinterpret_cast<const char*>(current->name));
        auto style = attribute(current, "style");
        style.erase(
            std::remove_if(style.begin(), style.end(), [](unsigned char ch) { return std::isspace(ch); }),
            style.end());
        for (auto& ch : style) ch = std::tolower(static_cast<unsigned char>(ch));
        if (tag == "template" || tag == "noscript" || tag == "style" ||
            (tag == "script" && attribute(current, "id") != "__NEXT_DATA__") ||
            xmlHasProp(current, BAD_CAST "hidden") || attribute(current, "aria-hidden") == "true" ||
            style.find("display:none") != string::npos || style.find("visibility:hidden") != string::npos) {
            xmlUnlinkNode(current);
            xmlFreeNode(current);
        } else {
            remove_hidden(current);
        }
    }
}

string compact_whitespace(string text) {
    for (const string sep : {"\u00a0", "\u202f", "\u200b"}) {
        std::size_t pos = 0;
        while ((pos = text.find(sep, pos)) != string::npos) text.replace(pos++, sep.size(), " ");
    }
    std::istringstream input(text);
    string result;
    for (string word; input >> word;) {
        if (!result.empty()) result += ' ';
        result += word;
    }
    return result;
}

std::u32string query_key(const string& query) {
    const auto text = compact_whitespace(query);
    std::u32string key;
    for (std::size_t i = 0; i < text.size();) {
        int length = static_cast<int>(std::min<std::size_t>(4, text.size() - i));
        const int value = xmlGetUTF8Char(BAD_CAST(text.data() + i), &length);
        if (value < 0 || length <= 0) throw std::runtime_error("Некорректный UTF-8 в запросе");
        char32_t ch = static_cast<char32_t>(value);
        if ((ch >= 'A' && ch <= 'Z') || (ch >= U'А' && ch <= U'Я')) ch += 32;
        key += ch == U'Ё' ? U'ё' : ch;
        i += length;
    }
    return key;
}

void check_query(xmlNode* root, const string& platform, json& result) {
    if (result.at("mode") == "replay") return;
    const auto links = find_nodes(root, "//link[@rel='canonical' and @href]");
    const string url = links.size() == 1 ? attribute(links.front(), "href") : "";
    if (platform == "profi") {
        if (result.at("mode") == "single" || url.empty()) return;
        const auto without_slash = [](std::string_view address) {
            if (!address.empty() && address.back() == '/') address.remove_suffix(1);
            return address;
        };
        const auto& expected = result.at("source_url").get_ref<const string&>();
        if (without_slash(url) != without_slash(expected))
            throw std::runtime_error("Другая рубрика Профи.ру в canonical: " + url);
        return;
    }
    const bool gis = platform == "2gis";
    const string prefix =
        gis ? "https://2gis.ru/spb/search/" : "https://uslugi.yandex.ru/2-saint-petersburg/";
    if (!url.empty() && url.rfind(prefix, 0) != 0)
        throw std::runtime_error("Неожиданный город или площадка в canonical");
    const auto inputs =
        find_nodes(root, gis ? "//input[@enterkeyhint='search' and @value and not(@type='hidden')]"
                             : "//input[@name='text' and contains(concat(' ',normalize-space(@class),' '),"
                               "' Textinput-Control ') and @value and not(@type='hidden')]");
    if (inputs.size() != 1) return;
    const string query = compact_whitespace(attribute(inputs.front(), "value"));
    if (query.empty()) return;
    if (result.at("mode") == "single") {
        if (url.empty()) return;
        result["query"] = query;
        result["source_url"] = url;
    } else if (query_key(result.at("query").get_ref<const string&>()) != query_key(query)) {
        throw std::runtime_error("В выдаче другой поисковый запрос: " + query);
    }
}

bool captcha(xmlNode* root) {
    return !find_nodes(root, "//form[contains(@action,'captcha')] | "
                             "//*[contains(@class,'SmartCaptcha') or contains(@class,'CheckboxCaptcha') "
                             "or contains(@class,'smart-captcha') or @id='captcha'] | "
                             "//text()[not(ancestor::script or ancestor::style) and "
                             "(contains(.,'Подтвердите, что вы не робот') or contains(.,'Вы не робот?') or "
                             "contains(.,'Вы робот?') or normalize-space()='SmartCaptcha')]")
                .empty();
}

bool ad_label(std::string_view word) {
    for (std::string_view label : {"Реклама", "реклама", "РЕКЛАМА"}) {
        if (word.rfind(label, 0) != 0) continue;
        const auto suffix = word.substr(label.size());
        return suffix.empty() || suffix == "," || suffix == "." || suffix == ":" || suffix == "·" ||
               suffix == "•" || suffix == "—";
    }
    return false;
}

string content(xmlNode* node) {
    std::unique_ptr<xmlChar, xmlFreeFunc> value(xmlNodeGetContent(node), xmlFree);
    return value ? reinterpret_cast<const char*>(value.get()) : "";
}

json profi_profiles(xmlNode* root, std::size_t count) {
    auto scripts = find_nodes(root, "//script[@id='__NEXT_DATA__']");
    if (scripts.size() != 1) throw std::runtime_error("Нет данных Профи.ру");
    const auto data = json::parse(content(scripts.front()));
    const auto& blocks = data.at("props").at("pageProps").at("legoData").at("legoLandingData").at("blocks");
    for (const auto& block : blocks) {
        if (block.value("id", "") != "PREP_DESCRIPTIONS_THEMSELVES") continue;
        const auto& profiles = block.at("descriptions");
        if (!profiles.is_array()) continue;
        if (profiles.size() == count) return profiles;
        json rendered = json::array();
        for (const auto& entry : profiles) {
            const auto& profile = entry.at("profile");
            const auto ugc = profile.find("ugc2");
            if (ugc != profile.end() && ugc->is_object() && ugc->value("html", json{}) == "") continue;
            rendered.push_back(entry);
        }
        if (rendered.size() == count) return rendered;
    }
    throw std::runtime_error("Не совпадает количество карточек Профи.ру");
}

std::vector<xmlNode*> card_nodes(xmlNode* root, const string& platform) {
    if (platform == "2gis")
        return find_nodes(root, "//div[div/a[starts-with(@href,'/spb/firm/') or "
                                "starts-with(@href,'https://2gis.ru/spb/firm/')]]");
    if (platform == "profi")
        return find_nodes(root, "//*[contains(@class,'PrepDescriptionThemselfCard_card__')]");
    if (platform == "yandex")
        return find_nodes(root, "//*[contains(concat(' ',normalize-space(@class),' '),' WorkerCard ')]");
    throw std::runtime_error("Неизвестная площадка");
}

std::pair<string, string> linked_profile(xmlNode* card, bool gis, int rank) {
    const auto links = find_nodes(
        card,
        gis ? "./div/a[starts-with(@href,'/spb/firm/') or starts-with(@href,'https://2gis.ru/spb/firm/')]"
            : ".//a[normalize-space(@aria-label) and (starts-with(@href,'/profile/') or "
              "starts-with(@href,'https://uslugi.yandex.ru/profile/'))]");
    const string host = gis ? "https://2gis.ru" : "https://uslugi.yandex.ru";
    const string prefix = host + (gis ? "/spb/firm/" : "/profile/");
    for (auto* link : links) {
        string href = attribute(link, "href");
        if (href.empty() || href.find_first_of(" \t\r\n") != string::npos) continue;
        if (href.front() == '/') href.insert(0, host);
        const auto start = prefix.size();
        const auto id = href.substr(start, href.find_first_of("/?#", start) - start);
        if (id.empty() || id == "." || id == "..") continue;

        string name;
        if (gis) {
            const auto titles = find_nodes(link, "./span/span[1]");
            if (titles.empty() || id.find_first_not_of("0123456789") != string::npos) continue;
            name = compact_whitespace(content(titles.front()));
        } else {
            name = compact_whitespace(attribute(link, "aria-label"));
        }
        if (!name.empty()) return {std::move(name), std::move(href)};
    }
    throw std::runtime_error("Нет имени или ссылки на профиль в карточке " + std::to_string(rank));
}

void parse_cards(xmlNode* root, json& result, const string& platform) {
    const auto cards = card_nodes(root, platform);
    json profiles;
    if (platform == "profi" && !cards.empty()) profiles = profi_profiles(root, cards.size());
    if (cards.empty() && find_nodes(root, "//text()[not(ancestor::script) and "
                                          "(normalize-space()='Ничего не найдено' or "
                                          "normalize-space()='Исполнители не найдены')]")
                             .empty())
        throw std::runtime_error("Не удалось распознать выдачу");

    json top = json::array();
    json ads = json::array();
    json unnamed = json::array();
    int rank = 0;
    for (auto* card : cards) {
        ++rank;
        bool is_ad =
            !find_nodes(card, "descendant-or-self::*[contains(translate(@class,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','"
                              "abcdefghijklmnopqrstuvwxyz'),'advert') or "
                              "contains(translate(@class,'ABCDEFGHIJKLMNOPQRSTUVWXYZ','"
                              "abcdefghijklmnopqrstuvwxyz'),'sponsor') or @aria-label='Реклама' or "
                              "@data-ad='true']")
                 .empty();
        string text;
        for (auto* part : find_nodes(card, ".//text()[not(ancestor::script)]")) {
            const string line = compact_whitespace(content(part));
            if (line.empty()) continue;
            if (ad_label(line)) is_ad = true;
            if (!text.empty()) text += ' ';
            text += line;
        }
        string name;
        string href;
        if (platform == "profi") {
            const auto names =
                find_nodes(card, ".//*[contains(@class,'PrepDescriptionThemselfCard_profileName__')]");
            const auto& profile = profiles.at(rank - 1).at("profile");
            if (names.size() != 1 || (name = compact_whitespace(content(names.front()))) !=
                                         compact_whitespace(profile.at("abbreviatedName").get<string>()))
                throw std::runtime_error("Не совпадает имя профиля в карточке " + std::to_string(rank));
            if (name.empty() && !is_ad) {
                unnamed.push_back(rank);
                continue;
            }
            if (!is_ad && top.size() == 5) continue;
            const string id = profile.at("id");
            if (name.empty() || id.empty() ||
                id.find_first_not_of("abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-") !=
                    string::npos)
                throw std::runtime_error("Не удалось сопоставить профиль " + std::to_string(rank));
            href = "https://profi.ru/profile/" + id + "/";
        } else {
            if (!is_ad && top.size() == 5) continue;
            auto [profile_name, profile_url] = linked_profile(card, platform == "2gis", rank);
            name = std::move(profile_name);
            href = std::move(profile_url);
        }
        if (text.empty()) throw std::runtime_error("Нет текста карточки " + std::to_string(rank));
        auto& item = (is_ad ? ads : top).emplace_back();
        item["source_rank"] = rank;
        item["name"] = std::move(name);
        item["profile_url"] = std::move(href);
        item["raw_text"] = std::move(text);
    }
    if (!unnamed.empty() && top.empty() && ads.empty())
        throw std::runtime_error("В рубрике Профи.ру нет карточек с именем");
    if (!unnamed.empty()) result["unnamed_card_ranks"] = std::move(unnamed);
    result["top5"] = std::move(top);
    result["ads"] = std::move(ads);
    result["status"] = cards.empty() ? "empty" : "ok";
}

}

void extract_html(const string& html, const string& platform_id, json& result) {
    if (html.size() > INT_MAX) throw std::runtime_error("Слишком большой HTML");
    const int flags = HTML_PARSE_NOERROR | HTML_PARSE_NOWARNING | HTML_PARSE_NONET;
    std::unique_ptr<xmlDoc, decltype(&xmlFreeDoc)> doc(
        htmlReadMemory(html.data(), static_cast<int>(html.size()), nullptr, "UTF-8", flags), xmlFreeDoc);
    auto* root = doc ? xmlDocGetRootElement(doc.get()) : nullptr;
    if (root) {
        remove_hidden(root);
        if (captcha(root)) result["status"] = "captcha";
    }
    if (result.at("status") != "parse_error") return;
    if (!root) throw std::runtime_error("Не удалось прочитать HTML");
    check_query(root, platform_id, result);
    parse_cards(root, result, platform_id);
}
