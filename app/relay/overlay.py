"""浮層：直播畫面上的天氣、時間、速度、地圖、文字、通知。全部畫在一個透明的網頁上（/o#浮層碼）。

這裡只送算好的結果。座標只有打開地圖時才送，而且先套用延遲和隱私區。沒有資料的項目就不送，畫面上不會出現錯誤訊息。
"""
from . import features


class Overlay:
    def __init__(self, store, engine, places, weather, chat):
        self.store, self.engine, self.places, self.weather, self.chat, self._city = store, engine, places, weather, chat, {}

    def picture(self, uid):
        """這位使用者現在的浮層。項目的順序就是同一個角落裡由上往下的順序。"""
        lang, items = self.store.setting(uid, 'lang', 'tw'), []
        for name, one in features.load(self.store.user(uid)).items():
            data = getattr(self, '_' + name)(uid, one['opt'], lang) if one['on'] else None
            if data is not None:
                items.append({'name': name, 'at': one['at'], 'opt': one['opt'], 'data': data})
        return {'t': 'o', 'lang': lang, 'items': items}

    def _weather(self, uid, opt, lang):
        if opt['by'] == 'pick':
            tw, cn, lat, lon = features.CITIES[opt['city']]
            city = tw if lang == 'tw' else cn
        else:
            last = self.places.of(uid).last
            if not last:
                return None
            _, lat, lon = last
            # 走到下一格時，新的城市名要幾秒才查得到，這段時間先用上一個
            city = self._city[uid] = self.weather.city(lat, lon, lang) or self._city.get(uid, '')
        now = self.weather.at(lat, lon)
        return now and {**now, 'city': city}

    def _clock(self, uid, opt, lang):
        return {}

    def _status(self, uid, opt, lang):
        phone = self.engine.view(uid)['phone']
        if not phone or not phone['kbps']:
            return None
        return {'kbps': round(phone['kbps'], -2), 'rtt': phone['rtt'] if opt['show'] == 'both' else None}

    def _speed(self, uid, opt, lang):
        return self.places.of(uid).speed(opt['reset'])

    def _map(self, uid, opt, lang):
        place = self.places.of(uid)
        data = place.map(opt['delay'], opt['hide'], self.places.home(uid) if opt['hide'] else None)
        return data and {**data, 'kmh': (place.speed('day') or {}).get('kmh')}

    def _cap(self, uid, opt, lang):
        return {}                    # 文字由 Moblin 直接給手機上的那一頁，不經過這裡

    def _text(self, uid, opt, lang):
        return {'text': opt['text']} if opt['text'] else None

    def _alert(self, uid, opt, lang):
        return self.chat.showing(uid)

    def _screen(self, uid, opt, lang):
        return {}
