'use strict';
const ttl = document.querySelector('#ttl');
window.consent.details().then(text => { document.querySelector('#details').textContent = text; });
document.querySelector('#deny').onclick = () => window.consent.decide(null);
document.querySelector('#allow').onclick = () => {
  const value = Number(ttl.value);
  if (!Number.isInteger(value) || value < 1 || value > 300) {
    document.querySelector('#error').textContent = 'Укажите целое число от 1 до 300.'; return;
  }
  window.consent.decide(value);
};
