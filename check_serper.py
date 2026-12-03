"""Tests your Serper key with one real search. Costs 1 credit.
Run from this folder: python check_serper.py"""
import pathlib
import sys

import httpx

env = {}
for line in pathlib.Path(".env").read_text(encoding="utf-8").splitlines():
    if "=" in line and not line.strip().startswith("#"):
        k, v = line.split("=", 1)
        env[k.strip()] = v.strip()

key = env.get("SERPER_API_KEY", "")
if not key:
    sys.exit("SERPER_API_KEY is empty in .env")

r = httpx.post("https://google.serper.dev/search",
               headers={"X-API-KEY": key},
               json={"q": "engineer india site:jobs.ashbyhq.com", "tbs": "qdr:d", "page": 1, "num": 10},
               timeout=20)
print("HTTP", r.status_code)
if r.status_code != 200:
    sys.exit(r.text[:300])
for i, item in enumerate(r.json().get("organic", []), 1):
    print(i, item.get("title"), "|", item.get("link"), "|", item.get("date", ""))
