import re
from typing import List, Dict, Optional
from urllib.parse import urljoin
from concurrent.futures import ThreadPoolExecutor, as_completed
from bs4 import BeautifulSoup
from src.crawler import BaseCrawler
import config


class CNmkvCrawler(BaseCrawler):
    def __init__(self):
        super().__init__("cnmkv", config.SITES["cnmkv"]["base_url"])

    def crawl_category(self, cat_key: str, limit: int = None, dedup=None, on_page=None) -> List[Dict]:
        cat_info = config.SITES["cnmkv"]["categories"][cat_key]
        base_path = cat_info["path"].rstrip("/")
        print(f"[{self.name}] Crawling category: {cat_info['name']}")

        movies = []
        page = 1
        max_pages = 5

        while True:
            if limit and len(movies) >= limit:
                break
            if page > max_pages:
                print(f"[{self.name}] Reached max pages ({max_pages}), stopping.")
                break

            if page == 1:
                url = urljoin(self.base_url + "/", base_path.lstrip("/"))
            else:
                url = urljoin(self.base_url + "/", f"{base_path}/page/{page}/".lstrip("/"))

            soup = self.get_soup(url)
            if not soup:
                break

            entries = soup.find_all("article", class_="entry") or soup.find_all("div", class_="entry")
            if not entries:
                entries = soup.select(".post,.item,.entry")

            if not entries:
                break

            remaining = limit - len(movies) if limit else len(entries)
            target_entries = entries[:remaining]

            page_movies = []
            stream_buffer = []
            with ThreadPoolExecutor(max_workers=2) as executor:
                future_map = {executor.submit(self._parse_entry, entry, dedup): entry for entry in target_entries}
                for future in as_completed(future_map):
                    movie = future.result()
                    if movie:
                        movies.append(movie)
                        page_movies.append(movie)
                        # Stream in small batches so GUI updates quickly without flickering
                        stream_buffer.append(movie)
                        if len(stream_buffer) >= 3 and on_page:
                            on_page(page, stream_buffer.copy())
                            stream_buffer.clear()
                if stream_buffer and on_page:
                    on_page(page, stream_buffer)

            if len(entries) < 5:
                break

            page += 1

        return movies

    def _parse_entry(self, entry: BeautifulSoup, dedup=None) -> Optional[Dict]:
        title_tag = entry.find("h2", class_="entry-title")
        if not title_tag:
            title_tag = entry.find("h2")
        if not title_tag:
            return None

        a_tag = title_tag.find("a")
        if not a_tag:
            return None

        detail_url = a_tag.get("href", "")
        title_text = a_tag.get_text(strip=True)

        year, region, genre, name = self._parse_title(title_text)
        if not name:
            return None

        # Incremental check
        if dedup and dedup.check_exists(name, year):
            return None

        # Extract cover image from entry
        cover_url = ""
        img_tag = entry.find("img")
        if img_tag and img_tag.get("src"):
            cover_url = urljoin(self.base_url + "/", img_tag["src"].lstrip("/"))

        links, description, detail_cover = self._crawl_detail(detail_url)
        if not links:
            return None

        if not cover_url and detail_cover:
            cover_url = detail_cover

        best_link = self._select_best_link(links)

        cover_path = self.download_cover(cover_url) if cover_url else ""

        return {
            "name": name,
            "year": year,
            "genre": genre,
            "link": best_link["url"],
            "size": best_link.get("size", ""),
            "size_bytes": best_link.get("size_bytes", 0),
            "source": self.name,
            "link_type": best_link.get("type", "未知"),
            "description": description,
            "cover_url": cover_url,
            "cover_path": cover_path,
        }

    def _parse_title(self, title: str):
        pattern = r"(\d{4})([^《]*)片《([^》]+)》"
        m = re.search(pattern, title)
        if m:
            year = m.group(1)
            region_type = m.group(2).strip()
            name = m.group(3).strip()

            region = ""
            genre = ""
            if "国" in region_type or "产" in region_type:
                region = "国产"
            elif "欧美" in region_type:
                region = "欧美"
            elif "日韩" in region_type or "韩" in region_type or "日" in region_type:
                region = "日韩"

            for g in ["剧情", "喜剧", "动作", "科幻", "恐怖", "悬疑", "爱情", "动画", "犯罪", "惊悚", "战争", "奇幻"]:
                if g in region_type:
                    genre = g
                    break

            if not genre:
                genre = region_type.replace(region, "").strip()

            return year, region, genre, name

        return "", "", "", title.replace("高清下载", "").strip()

    def _crawl_detail(self, url: str):
        soup = self.get_soup(url)
        if not soup:
            return [], "", ""

        content = soup.find("div", class_="entry-content")
        if not content:
            content = soup.find("article") or soup

        links = []
        description = ""
        cover_url = ""

        # Extract cover from detail page
        img_in_content = content.find("img")
        if img_in_content and img_in_content.get("src"):
            cover_url = img_in_content["src"]

        # Extract links
        for a in content.find_all("a", href=True):
            href = a["href"]
            text = a.get_text(strip=True)

            if "pan.quark.cn" in href or "quark" in href:
                links.append({"url": href, "type": "夸克网盘", "size": "", "size_bytes": 0})
            elif "pan.baidu.com" in href:
                links.append({"url": href, "type": "百度网盘", "size": "", "size_bytes": 0})
            elif "pan.xunlei.com" in href:
                links.append({"url": href, "type": "迅雷网盘", "size": "", "size_bytes": 0})

        # Extract description - try multiple strategies
        # Strategy 1: look for explicit markers in paragraphs
        for p in content.find_all("p"):
            p_text = p.get_text(strip=True)
            for marker in ["剧情简介：", "剧情简介", "简介：", "影片简介：", "故事简介："]:
                if marker in p_text:
                    desc = p_text.split(marker, 1)[-1].strip()
                    for dl_marker in ["https://pan.", "更新", "下载", "复制链接", "迅雷"]:
                        dl_idx = desc.find(dl_marker)
                        if dl_idx != -1:
                            desc = desc[:dl_idx].strip()
                    description = desc[:500]
                    break
            if description:
                break

        # Strategy 2: find the longest paragraph without download links and not too short
        if not description:
            longest = ""
            for p in content.find_all("p"):
                p_text = p.get_text(strip=True)
                if len(p_text) < 40:
                    continue
                # Skip paragraphs whose <a> tags point to pan/download links
                # (some pages wrap images in <a>, which is fine)
                has_download_link = False
                for a in p.find_all("a", href=True):
                    href = a.get("href", "")
                    if any(k in href for k in ["pan.", "quark", "baidu", "xunlei", "magnet", "go.php"]):
                        has_download_link = True
                        break
                if has_download_link:
                    continue
                if any(k in p_text for k in ["下载", "网盘", "迅雷", "磁力", "https://pan"]):
                    continue
                if len(p_text) > len(longest):
                    longest = p_text
            if longest:
                description = longest[:500]

        # Strategy 3: look in the first div text for markers
        if not description:
            first_div = content.find("div")
            if first_div:
                div_text = first_div.get_text(strip=True)
                for marker in ["剧情简介：", "剧情简介", "简介："]:
                    idx = div_text.find(marker)
                    if idx != -1:
                        desc = div_text[idx + len(marker):].strip()
                        for dl_marker in ["https://pan.", "更新", "下载"]:
                            dl_idx = desc.find(dl_marker)
                            if dl_idx != -1:
                                desc = desc[:dl_idx].strip()
                        description = desc[:500]
                        break

        return links, description, cover_url

    def _select_best_link(self, links: List[Dict]) -> Dict:
        priority = {"夸克网盘": 0, "百度网盘": 1, "迅雷网盘": 2}
        links.sort(key=lambda x: priority.get(x["type"], 99))
        return links[0] if links else {}
