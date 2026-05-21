import os
import random
import requests
from requests.adapters import HTTPAdapter
from bs4 import BeautifulSoup
import time
from typing import Optional
import config


import socket

class BaseCrawler:
    def __init__(self, name: str, base_url: str):
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.session = requests.Session()
        self.session.headers.update(config.HEADERS)
        # Larger connection pool for concurrent crawling
        adapter = HTTPAdapter(pool_connections=10, pool_maxsize=20)
        self.session.mount("http://", adapter)
        self.session.mount("https://", adapter)
        # Ensure DNS lookups also have a timeout ceiling
        socket.setdefaulttimeout(10)

    def _headers_for(self, url: str) -> dict:
        h = dict(config.HEADERS)
        h["Referer"] = self.base_url + "/"
        # Do NOT set Accept-Encoding manually; requests handles gzip/deflate automatically.
        # Adding it manually prevents requests from decompressing the response.
        h["Connection"] = "keep-alive"
        h["Upgrade-Insecure-Requests"] = "1"
        return h

    def get_soup(self, url: str, retries: int = 2) -> Optional[BeautifulSoup]:
        # Small random delay before each request to avoid triggering anti-bot
        time.sleep(random.uniform(0.3, 0.8))

        session = requests.Session()
        session.headers.update(self._headers_for(url))
        adapter = HTTPAdapter(pool_connections=5, pool_maxsize=10)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        for i in range(retries):
            try:
                # (connect timeout, read timeout) — strict to avoid hanging
                resp = session.get(url, timeout=(5, 8))
                resp.raise_for_status()
                resp.encoding = "utf-8"
                return BeautifulSoup(resp.text, "lxml")
            except requests.exceptions.HTTPError as e:
                print(f"[{self.name}] HTTP {e.response.status_code}: {url}")
                if i < retries - 1:
                    time.sleep(1)
            except requests.exceptions.ConnectTimeout:
                print(f"[{self.name}] Connect timeout: {url}")
                if i < retries - 1:
                    time.sleep(1)
            except requests.exceptions.ReadTimeout:
                print(f"[{self.name}] Read timeout: {url}")
                if i < retries - 1:
                    time.sleep(1)
            except Exception as e:
                print(f"[{self.name}] Request failed ({i+1}/{retries}): {url} - {type(e).__name__}: {e}")
                if i < retries - 1:
                    time.sleep(1)
        return None

    def is_alive(self) -> bool:
        try:
            s = requests.Session()
            s.headers.update(self._headers_for(self.base_url))
            resp = s.get(self.base_url, timeout=(3, 5))
            return resp.status_code == 200
        except Exception:
            return False

    def parse_size(self, size_str: str) -> float:
        size_str = size_str.upper().replace(",", "")
        units = {"B": 1, "KB": 1024, "MB": 1024**2, "GB": 1024**3, "TB": 1024**4}
        for unit, factor in units.items():
            if unit in size_str:
                try:
                    num = float(size_str.replace(unit, "").strip())
                    return num * factor
                except ValueError:
                    return 0.0
        return 0.0

    def download_cover(self, url: str) -> str:
        if not url:
            return ""
        import hashlib
        ext = url.split("?")[0].split(".")[-1]
        if ext not in ("jpg", "jpeg", "png", "webp", "gif"):
            ext = "jpg"
        filename = hashlib.md5(url.encode()).hexdigest() + "." + ext
        filepath = os.path.join(config.COVERS_DIR, filename)
        if os.path.exists(filepath):
            return filepath
        try:
            # Use a fresh session to avoid thread contention during concurrent downloads
            s = requests.Session()
            s.headers.update(config.HEADERS)
            resp = s.get(url, timeout=(5, 8))
            resp.raise_for_status()
            with open(filepath, "wb") as f:
                f.write(resp.content)
            return filepath
        except Exception as e:
            print(f"[{self.name}] Cover download failed: {url} - {e}")
            return ""
