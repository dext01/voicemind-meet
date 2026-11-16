'use strict';
// The v1 key is retained so existing installations keep their local history.
const MeetingHistory = (() => {
  const key = 'voicemind-recent-meetings-v1';
  function cleanURL(raw) {
    const url = new URL(raw);
    if (url.protocol !== 'https:' || url.username || url.password || url.pathname === '/' || raw.length > 1500) throw new Error('Invalid meeting');
    url.search = ''; url.hash = '';
    return url.href;
  }
  function normalize(data) {
    if (!Array.isArray(data)) return [];
    const seen = new Set(); const items = [];
    for (const item of data) {
      if (!item || typeof item.url !== 'string' || !Number.isFinite(item.time) || item.time < 0 || item.time > 8640000000000000) continue;
      try {
        const url = cleanURL(item.url);
        if (seen.has(url)) continue;
        seen.add(url);
        items.push({ url, time: item.time, name: typeof item.name === 'string' ? item.name.trim().slice(0, 80) : '' });
        if (items.length === 30) break;
      } catch { /* Ignore damaged local entries, never render them as trusted links. */ }
    }
    return items;
  }
  function title(item) {
    if (item.name) return item.name;
    const path = new URL(item.url).pathname.slice(1);
    if (/^voicemind-[a-f0-9]{32}$/i.test(path)) return 'Разговор ' + new Date(item.time).toLocaleDateString('ru-RU', { day: 'numeric', month: 'short' });
    try { return decodeURIComponent(path); } catch { return path; }
  }
  function upsert(items, raw, name, time = Date.now()) {
    const url = cleanURL(raw);
    return normalize([{ url, time, name }, ...items.filter(item => item.url !== url)]);
  }
  return { key, cleanURL, normalize, title, upsert };
})();
if (typeof module !== 'undefined') module.exports = MeetingHistory;
