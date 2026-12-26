// 控制頁的時鐘。這一頁平常沒有顯示在 OBS 的畫面上，瀏覽器會把一般的計時器降到一分鐘一次；Worker 裡的不會。
setInterval(() => postMessage(0), 1000);
