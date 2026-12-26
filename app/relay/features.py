"""可選功能的清單、預設值和驗證。每一項都是獨立的開關，預設只開不用定位的天氣和時間。"""
import json

from .accounts import clean
from .errors import Refused

PLACES = ('tl', 'tr', 'bl', 'br', 'bc')
ZONES = {'Asia/Taipei': 8, 'Asia/Bangkok': 7, 'Asia/Tokyo': 9}      # 都沒有日光節約時間
# 代號：繁體、簡體、緯度、經度（市中心，只到小數 1 位，拿來查天氣）
CITIES = {
    'taipei': ('台北', '台北', 25.0, 121.5), 'newtaipei': ('新北', '新北', 25.0, 121.4), 'keelung': ('基隆', '基隆', 25.1, 121.7),
    'taoyuan': ('桃園', '桃园', 25.0, 121.3), 'hsinchu': ('新竹', '新竹', 24.8, 121.0), 'miaoli': ('苗栗', '苗栗', 24.6, 120.8),
    'taichung': ('台中', '台中', 24.1, 120.7), 'changhua': ('彰化', '彰化', 24.1, 120.5), 'nantou': ('南投', '南投', 23.9, 120.7),
    'yunlin': ('雲林', '云林', 23.7, 120.5), 'chiayi': ('嘉義', '嘉义', 23.5, 120.4), 'tainan': ('台南', '台南', 23.0, 120.2),
    'kaohsiung': ('高雄', '高雄', 22.6, 120.3), 'pingtung': ('屏東', '屏东', 22.7, 120.5), 'yilan': ('宜蘭', '宜兰', 24.8, 121.8),
    'hualien': ('花蓮', '花莲', 24.0, 121.6), 'taitung': ('台東', '台东', 22.8, 121.1), 'penghu': ('澎湖', '澎湖', 23.6, 119.6),
    'kinmen': ('金門', '金门', 24.4, 118.3), 'hongkong': ('香港', '香港', 22.3, 114.2), 'macau': ('澳門', '澳门', 22.2, 113.5),
    'beijing': ('北京', '北京', 39.9, 116.4), 'shanghai': ('上海', '上海', 31.2, 121.5), 'guangzhou': ('廣州', '广州', 23.1, 113.3),
    'shenzhen': ('深圳', '深圳', 22.5, 114.1), 'hangzhou': ('杭州', '杭州', 30.3, 120.2), 'nanjing': ('南京', '南京', 32.1, 118.8),
    'suzhou': ('蘇州', '苏州', 31.3, 120.6), 'xiamen': ('廈門', '厦门', 24.5, 118.1), 'wuhan': ('武漢', '武汉', 30.6, 114.3),
    'changsha': ('長沙', '长沙', 28.2, 112.9), 'chengdu': ('成都', '成都', 30.7, 104.1), 'chongqing': ('重慶', '重庆', 29.6, 106.6),
    'xian': ('西安', '西安', 34.3, 108.9), 'tianjin': ('天津', '天津', 39.1, 117.2), 'qingdao': ('青島', '青岛', 36.1, 120.4),
    'kunming': ('昆明', '昆明', 25.0, 102.7), 'tokyo': ('東京', '东京', 35.7, 139.7), 'osaka': ('大阪', '大阪', 34.7, 135.5),
    'kyoto': ('京都', '京都', 35.0, 135.8), 'nagoya': ('名古屋', '名古屋', 35.2, 136.9), 'fukuoka': ('福岡', '福冈', 33.6, 130.4),
    'sapporo': ('札幌', '札幌', 43.1, 141.4), 'naha': ('沖繩那霸', '冲绳那霸', 26.2, 127.7), 'seoul': ('首爾', '首尔', 37.6, 127.0),
    'busan': ('釜山', '釜山', 35.2, 129.1), 'jeju': ('濟州', '济州', 33.5, 126.5), 'bangkok': ('曼谷', '曼谷', 13.8, 100.5),
    'pattaya': ('芭達雅', '芭提雅', 12.9, 100.9), 'chiangmai': ('清邁', '清迈', 18.8, 99.0), 'phuket': ('普吉', '普吉', 7.9, 98.4),
    'hanoi': ('河內', '河内', 21.0, 105.8), 'danang': ('峴港', '岘港', 16.1, 108.2), 'saigon': ('胡志明市', '胡志明市', 10.8, 106.7),
    'singapore': ('新加坡', '新加坡', 1.3, 103.8), 'kualalumpur': ('吉隆坡', '吉隆坡', 3.1, 101.7), 'penang': ('檳城', '槟城', 5.4, 100.3),
    'bali': ('峇里島', '巴厘岛', -8.7, 115.2), 'manila': ('馬尼拉', '马尼拉', 14.6, 121.0), 'cebu': ('宿霧', '宿务', 10.3, 123.9),
    'london': ('倫敦', '伦敦', 51.5, -0.1), 'paris': ('巴黎', '巴黎', 48.9, 2.4), 'newyork': ('紐約', '纽约', 40.7, -74.0),
    'losangeles': ('洛杉磯', '洛杉矶', 34.1, -118.2), 'sanfrancisco': ('舊金山', '旧金山', 37.8, -122.4), 'vancouver': ('溫哥華', '温哥华', 49.3, -123.1),
    'toronto': ('多倫多', '多伦多', 43.7, -79.4), 'sydney': ('雪梨', '悉尼', -33.9, 151.2), 'melbourne': ('墨爾本', '墨尔本', -37.8, 145.0)}

SIZES = ('m', 's', 'l', 'xl')       # 標準、小、大、特大
# 名稱：預設開不開、預設位置、可以設定的（第一個是預設；整數＝自己填的文字最多幾個字）
FEATURES = {
    'weather': (True, 'tl', {'by': ('pick', 'phone'), 'city': tuple(CITIES), 'unit': ('c', 'f'), 'size': SIZES}),
    'clock': (True, 'tl', {'zone': tuple(ZONES), 'size': SIZES}),
    'status': (False, 'tr', {'show': ('speed', 'both'), 'size': SIZES}),
    'speed': (False, 'tl', {'unit': ('km', 'mi'), 'reset': ('day', 'live'), 'size': SIZES}),
    'map': (False, 'br', {'delay': (10, 30, 0), 'hide': (500, 1000, 0)}),
    'cap': (False, 'bc', {'size': SIZES}),
    'text': (False, 'bl', {'text': 40, 'size': SIZES}),
    'alert': (False, 'tr', {'size': SIZES}),
    'screen': (True, 'tl', {'open': 20, 'away': 20, 'end': 20})}       # OBS 的開場、暫離、收播畫面上的字


def load(db):
    """這位使用者的每一項：{名稱: {on, at, opt}}。沒存過、或存的值已經不在清單上，就用預設。db 是 None：全部用預設。"""
    saved = {r['name']: r for r in db.all('SELECT * FROM features')} if db else {}
    out = {}
    for name, (on, at, opts) in FEATURES.items():
        r = saved.get(name)
        have = json.loads(r['opt']) if r else {}
        opt = {k: have[k] if k in have and (isinstance(v, int) or have[k] in v) else '' if isinstance(v, int) else v[0] for k, v in opts.items()}
        out[name] = {'on': bool(r['enabled']) if r else on, 'at': r['place'] if r else at, 'opt': opt}
    return out


def save(db, name, change):
    """改一項。每一個值都要在清單上，文字以外不接受自己填的內容。"""
    if name not in FEATURES:
        raise Refused('value')
    opts, one = FEATURES[name][2], load(db)[name]
    for k, v in change.items():
        if k == 'on' and isinstance(v, bool):
            one['on'] = v
        elif k == 'at' and v in PLACES:
            one['at'] = v
        elif k == 'opt' and isinstance(v, dict) and set(v) <= set(opts):
            for o, x in v.items():
                allowed = opts[o]
                if isinstance(allowed, int):
                    one['opt'][o] = clean(x, allowed) if str(x).strip() else ''
                elif isinstance(x, bool) or x not in allowed:
                    raise Refused('value')
                else:
                    one['opt'][o] = x
        else:
            raise Refused('value')
    db.run('INSERT INTO features VALUES(?,?,?,?) ON CONFLICT(name) DO UPDATE SET enabled=excluded.enabled, place=excluded.place, opt=excluded.opt',
           name, int(one['on']), one['at'], json.dumps(one['opt'], ensure_ascii=False))
    return one
