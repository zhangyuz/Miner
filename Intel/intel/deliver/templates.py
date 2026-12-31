from string import Template

INK, GREY, RULE, GREEN, RED, AMBER = '#1f2328', '#6b7280', '#eceef1', '#15803d', '#b91c1c', '#b45309'
LABEL_COLOURS = {'看多': GREEN, '看空': RED, '分歧': AMBER}

LINES = (f'.time{{width:44px;vertical-align:top;font-size:12px;color:{GREY};padding:6px 6px 6px 0}}'
         '.line{font-size:14px;line-height:1.5;padding:5px 0}'
         f'.time,.line{{border-bottom:1px solid {RULE}}}.line small{{font-size:12px;color:{GREY}}}'
         f'.line a{{color:{GREY};text-decoration:underline;text-decoration-color:#c4c9d0}}'
         f'.more{{font-size:12px;line-height:1.5;color:{GREY};padding-left:8px;text-indent:-8px}}'
         f'.up{{color:{GREEN};font-weight:600}}.down{{color:{RED};font-weight:600}}.mix{{color:{AMBER};font-weight:600}}')
SIDES = {'看多': 'up', '看空': 'down', '多空': 'mix'}

PAGE = Template(f"""\
<!DOCTYPE html>
<html lang="zh-CN">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>$heading</title>
<style>{LINES}</style></head>
<body style="margin:0;background:#f3f4f6;color:{INK};\
font-family:-apple-system,'PingFang SC','Microsoft YaHei',Helvetica,Arial,sans-serif">
<div style="max-width:640px;margin:0 auto;background:#ffffff;padding:18px 16px 24px">
<div style="font-size:21px;font-weight:700;line-height:1.4">$heading</div>
<div style="font-size:12px;color:{GREY};margin-top:2px">$meta</div>
$body</div>
</body>
</html>
""")

TABLE = 'width:100%;border-collapse:collapse'
HEADING = f'margin:26px 0 4px;font-size:17px;font-weight:700;border-bottom:2px solid {INK};padding-bottom:4px'
BOX = 'background:#fff7ed;border-radius:8px;padding:10px 14px;margin-top:14px'
BOX_HEADING = 'font-size:13px;font-weight:700;color:#c2410c'
ENTRY = 'padding:8px 0'
_CARD = 'padding:10px 12px;margin-top:10px;border-radius:0 6px 6px 0;border-left:4px solid '
CARDS = {'热门': f'{_CARD}{RED};background:#fef2f2', '升温': f'{_CARD}{AMBER};background:#fffbeb'}
GROUP = 'font-size:14px;font-weight:700;margin-top:16px;padding:4px 8px;border-radius:4px;background:#f3f4f6'
NUMBER = f'vertical-align:top;width:22px;padding:10px 0;color:{GREY};font-size:14px;border-bottom:1px solid {RULE}'
NUMBERED = f'padding:10px 0;border-bottom:1px solid {RULE}'
COLUMN = f'text-align:left;font-size:12px;font-weight:400;color:{GREY};padding:4px 8px 4px 0'
CELL = f'vertical-align:top;font-size:13px;padding:8px 8px 8px 0;border-top:1px solid {RULE}'
TITLE = 'font-size:15px;font-weight:600;line-height:1.45'
TEXT = 'font-size:14px;line-height:1.55;margin-top:2px'
SMALL = f'font-size:12px;color:{GREY};margin-top:3px'
NOTE = f'font-size:12px;color:{GREY};margin-top:12px'
NOTE_BESIDE = f'font-size:12px;font-weight:400;color:{GREY}'
CHIP = ('display:inline-block;background:#eef4ff;color:#0b4fb3;font-size:12px;border-radius:4px;'
        'padding:0 6px;margin:4px 4px 0 0')
ROWS = 'border-collapse:collapse;margin-top:6px'
ROW_LABEL = 'vertical-align:top;white-space:nowrap;font-size:13px;font-weight:600;padding:3px 12px 3px 0;color:'
ROW_TEXT = 'font-size:14px;line-height:1.55;padding:3px 0'
POINTS = 'margin:4px 0 0;padding-left:18px;font-size:14px;line-height:1.6'
LINK = 'color:#0969da;text-decoration:none'
TITLE_LINK = f'color:{INK};text-decoration:underline;text-decoration-color:#c4c9d0'
