#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
render.py — يملأ قوالب النشر (@NAME@) ويرفض أي متغير ناقص أو زائد.

    python3 deploy/render.py TEMPLATE OUTPUT KEY=VALUE [KEY=VALUE ...]

يُستخدم من install.sh. لا يعتمد إلا على مكتبة بايثون القياسية.
"""
import os
import re
import sys

PLACEHOLDER = re.compile(r"@([A-Z][A-Z0-9_]*)@")


def render(text, values):
    used = set()

    def sub(m):
        k = m.group(1)
        if k not in values:
            raise KeyError("متغير القالب غير معرّف: " + k)
        used.add(k)
        return values[k]

    out = PLACEHOLDER.sub(sub, text)
    unused = set(values) - used
    if unused:
        raise KeyError("متغيرات لا يستخدمها القالب: " + ", ".join(sorted(unused)))
    return out


def main(argv):
    if len(argv) < 3:
        print(__doc__)
        return 2
    tpl, out = argv[1], argv[2]
    values = {}
    for a in argv[3:]:
        if "=" not in a:
            print("وسيط غير صالح (متوقع KEY=VALUE): " + a, file=sys.stderr)
            return 2
        k, v = a.split("=", 1)
        values[k] = v
    with open(tpl, encoding="utf-8") as f:
        text = f.read()
    try:
        res = render(text, values)
    except KeyError as e:
        print("render: %s  (%s)" % (e.args[0], tpl), file=sys.stderr)
        return 1
    tmp = out + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        f.write(res)
    os.replace(tmp, out)          # كتابة ذرّية: لا يبقى ملف نصف مكتوب
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
