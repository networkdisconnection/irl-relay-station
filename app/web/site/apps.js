// 手機上的直播 App：名稱、去哪裡下載、怎麼匯入。連結的格式對照過各家的文件、原始碼和安裝檔，見 docs/decisions.md。
export const APPS = {
  ios: ['Moblin', 'https://apps.apple.com/app/id6466745933'],
  irlpro: ['IRL Pro', 'https://play.google.com/store/apps/details?id=app.irlpro.android'],
  iw: ['IRLwhatever', 'https://play.google.com/store/apps/details?id=com.irlwhatever.app'],
  larix: ['Larix', 'https://softvelum.com/larix/larix-broadcaster-android-apk/'] };

/** 手機的位元率（kbps）。Twitch 大約收到 6,000 為止；H.265 同樣的畫質，大約少三成。 */
const KBPS = { avc: { 30: 5000, 60: 6000 }, hevc: { 30: 3500, 60: 4200 } }, OBS = { 30: 4500, 60: 6000 }, AUDIO = 128;
const hour = kbps => (kbps * 3600 / 8e6).toFixed(1);

/** 每秒幾格、哪一種影像格式，說明和匯入的連結要填什麼。gb：手機一小時的流量；both：再加上電腦的 OBS 送回來的。 */
export function quality(fps, format) {
  const kbps = KBPS[format][fps], obs = OBS[fps];
  return { fps, format, codec: { avc: 'H.264', hevc: 'H.265' }[format], kbps, obs, gb: hour(kbps + AUDIO), both: hour(kbps + obs + 2 * AUDIO) };
}

/** 延遲目標選幾秒，每一段連線要等多久（毫秒）：手機到中繼站；電腦打不開 Twitch 時，OBS 收畫面和送回來。等得越短，缺的封包越來不及重送。 */
export const WAITS = { 1: [1000, 1000], 2: [2000, 1500], 3: [3000, 2000] };
/** 給 OBS 的網址，換成要等這麼久。OBS 用的 ffmpeg 單位是微秒。 */
export const paced = (url, ms) => url.replace(/\blatency=\d+/, `latency=${ms * 1000}`);

/** 自動降位元率的方式，選它們自己建議 SRT 用的。同一個數字在兩家的意思不同：3 在 IRL Pro 是舊的方式。 */
const ABR = { irlpro: 4, larix: 3 };

const query = pairs => pairs.map(([k, v]) => `${k}=${encodeURIComponent(v)}`).join('&'), group = (at, set) => Object.entries(set).map(([k, v]) => [`${at}[${k}]`, v]);

/** Moblin 的欄位名稱和範圍照它的原始碼。超出範圍時，它會拒絕整份。
    own：對方的 Moblin 裡已經有自己的設定，只加上串流：不切換過去，也不動瀏覽器首頁和快捷按鈕。 */
function moblin({ streamid, passphrase, latency }, url, web, backup, q, [live, spare], own) {
  const video = { codec: { avc: 'H.264/AVC', hevc: 'H.265/HEVC' }[q.format], resolution: '1920x1080', fps: Number(q.fps), bitrate: q.kbps * 1000, maxKeyFrameInterval: 2 }, audio = { codec: 'AAC', bitrate: AUDIO * 1000 };
  const streams = [{
    name: live, ...(own ? {} : { selected: true }), backgroundStreaming: true, url: `${url}?streamid=${streamid}&passphrase=${passphrase}`, video, audio,
    srt: { latency, implementation: 'Official', adaptiveBitrateEnabled: true } }];          // 一定要 Official：它自家的 SRT 不處理 passphrase，會被拒絕
  if (backup) streams.push({ name: spare, backgroundStreaming: true, url: backup, video, audio });
  const panel = { webBrowser: { home: web }, quickButtons: { buttons: ['Browser', 'Lock screen'].map(type => ({ type, enabled: true, page: 1 })) } };
  return `moblin://?${encodeURIComponent(JSON.stringify({ streams, ...(own ? {} : panel) }))}`;
}

/** 匯入的連結。given：後端給的 {srt, bond, web, backup}，只給這一次；two：同時用兩個網路；q：畫質；names：直播和備援在 Moblin 裡的名稱；own：保留 Moblin 裡原本的設定。 */
export function importing(app, { srt, bond, web, backup }, q, two, names, own) {
  const url = two ? bond : srt.url;
  if (app === 'ios') return moblin(srt, url, web, backup, q, names, own);
  if (app === 'iw') return `irlwhatever://settings?${query([['connectionName', 'IRL'], ['destination', `${url}?streamid=${srt.streamid}`], ['srtLatency', srt.latency], ['srtPassphrase', srt.passphrase]])}`;
  return `larix://set/v1/?${query([
    ...group('conn[]', { url, name: 'IRL', overwrite: 'on', mode: 'va', srtmode: 'c', srtlatency: srt.latency, srtpass: srt.passphrase, srtstreamid: srt.streamid }),
    ...group('enc[vid]', { res: '1920x1080', fps: q.fps, bitrate: q.kbps, format: q.format, keyframe: 2, adaptiveBitrate: ABR[app] }),      // 格式一定要指定：IRL Pro 走 SRT 時，自己會選 HEVC
    ...group('enc[aud]', { bitrate: AUDIO, channels: 2, samples: 48000 })])}`;
}
