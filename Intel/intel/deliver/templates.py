"""Email skeletons (``string.Template``). Every substituted value is escaped by the caller
(``intel.deliver.email``); these strings hold no user text. Inline styles only: mail clients drop
``<style>`` blocks and external CSS.

Kept as Python constants (not .html files) so they ship with the package without package-data config.
"""
from __future__ import annotations

from string import Template

PAGE = Template("""\
<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><title>$title</title></head>
<body style="margin:0;padding:16px;background:#f6f7f9;color:#1f2328;\
font-family:-apple-system,'PingFang SC','Microsoft YaHei',Helvetica,Arial,sans-serif;\
font-size:14px;line-height:1.6">
<div style="max-width:720px;margin:0 auto;background:#ffffff;padding:20px;border-radius:6px">
<h2 style="margin:0 0 4px 0;font-size:20px">$heading</h2>
<div style="color:#656d76;font-size:12px;margin-bottom:12px">$subheading</div>
$body
<div style="color:#8c959f;font-size:11px;margin-top:20px;border-top:1px solid #d0d7de;\
padding-top:8px">$footer</div>
</div>
</body>
</html>
""")

SECTION = Template("""\
<h3 style="margin:18px 0 6px 0;font-size:16px;border-left:3px solid #0969da;\
padding-left:8px">$heading</h3>
$content
""")

PARAGRAPH = Template('<p style="margin:6px 0">$text</p>\n')

NOTE = Template('<p style="margin:6px 0;color:#656d76;font-size:12px">$text</p>\n')

EMPTY = '<p style="margin:6px 0;color:#8c959f">无</p>\n'

LIST = Template('<ul style="margin:4px 0 8px 0;padding-left:20px">\n$rows</ul>\n')

ROW = Template('<li style="margin:2px 0">$content</li>\n')

STORY = Template("""\
<div style="margin:8px 0 12px 0">
<div style="font-weight:600">$title</div>
<div style="color:#656d76;font-size:12px">$meta</div>
$extra$items</div>
""")

ITEM = Template('<li style="margin:2px 0;font-size:13px">'
                '<span style="color:#656d76">$who</span> $text$link</li>\n')

LINK = Template(' <a href="$href" style="color:#0969da">$label</a>')

THEME = Template("""\
<div style="margin:8px 0 12px 0">
<div style="font-weight:600">$title</div>
<div style="color:#656d76;font-size:12px">$meta</div>
$reasons</div>
""")

TICKERS = Template('<span style="font-family:Menlo,Consolas,monospace;color:#0550ae">$text</span>')
