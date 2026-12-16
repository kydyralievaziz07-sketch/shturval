"""Собирает kamery.html: подставляет cameras.json в шаблон kamery.tpl.html.
Запуск из корня репозитория:  python3 tools/kamery/build_page.py"""
import json, os, datetime
HERE = os.path.dirname(os.path.abspath(__file__))
cams = json.load(open(os.path.join(HERE, "cameras.json"), encoding="utf-8"))
tpl = open(os.path.join(HERE, "kamery.tpl.html"), encoding="utf-8").read()
page = tpl.replace("/*CAMS*/[]", json.dumps(cams, ensure_ascii=False, separators=(",", ":")))
page = page.replace("/*BUILT*/", datetime.date.today().strftime("%d.%m.%Y"))
open(os.path.join(HERE, "..", "..", "kamery.html"), "w", encoding="utf-8").write(page)
print("kamery.html:", len(cams), "камер")
