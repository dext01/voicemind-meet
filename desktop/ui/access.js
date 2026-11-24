'use strict';
const until = Number(location.hash.slice(1));
const time = document.querySelector('#time');
function update() {
  const seconds = Math.max(0, Math.ceil((until - Date.now()) / 1000));
  time.textContent = Math.floor(seconds / 60) + ':' + String(seconds % 60).padStart(2, '0');
}
document.querySelector('#stop').onclick = () => window.access.stop();
update(); setInterval(update, 250);
