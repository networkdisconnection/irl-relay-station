"""離線卡上的圈圈：從中間往外擴散、越來越淡的四個圈。每 1.25 秒重複一次，所以接回開頭時看不出來。

把 5 秒、每秒 30 張的灰階圖寫到標準輸出，make.sh 拿去當遮罩。用法：rings.py <寬> <高>
"""
import math
import sys

w, h = int(sys.argv[1]), int(sys.argv[2])
for n in range(150):
    top = bytearray(w * (h // 2))                # 上下左右對稱，只算左上那一塊
    for i in range(4):
        far = 1 - (1 - (n / 150 + i / 4) % 1) ** 2.2             # 0 是中間，1 是最外面。一開始快，越來越慢
        r, light = far * .6 * max(w, h), 51 * (1 - far)
        for y in range(max(0, int(h / 2 - r - 3)), h // 2):
            dy = h / 2 - y - .5
            reach = math.sqrt(max(0, (r + 2) ** 2 - dy * dy))
            skip = math.sqrt((r - 2) ** 2 - dy * dy) if r - 2 > dy else 0
            for x in range(max(0, int(w / 2 - reach)), min(w // 2, int(w / 2 - skip) + 1)):
                v = 2 - abs(math.hypot(w / 2 - x - .5, dy) - r)  # 線寬 3 個像素，邊緣是柔的
                if v > 0:
                    top[y * w + x] = min(255, top[y * w + x] + round(light * min(1, v)))
    rows = [top[y * w:y * w + w // 2] for y in range(h // 2)]
    rows = [a + a[::-1] for a in rows]
    sys.stdout.buffer.write(b''.join(rows + rows[::-1]))
