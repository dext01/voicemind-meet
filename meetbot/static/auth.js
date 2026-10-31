'use strict';
const next = new URLSearchParams(location.search).get('next') || '/';
const destination = /^\/m\/[\w-]{1,80}$|^\/(help|access|settings)$/.test(next) ? next : '/';
document.querySelector('#login-form').addEventListener('submit', async e => {
  e.preventDefault(); const form=e.target, button=form.querySelector('button'), error=document.querySelector('#login-error');
  error.hidden=true;button.disabled=true;
  try {
    const response=await fetch('/api/session',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:form.elements.password.value})});
    const data=await response.json();
    if(!response.ok) throw new Error(typeof data.detail==='string'?data.detail:'Не удалось войти');
    form.reset();location.replace(destination);
  } catch(ex) {error.textContent=ex.message;error.hidden=false;button.disabled=false;}
});
const ticket = new URLSearchParams(location.hash.slice(1)).get('ticket');
if (ticket) {
  history.replaceState(null, '', location.pathname + location.search);
  const button = document.querySelector('#login-form button'); button.disabled = true;
  fetch('/api/local-session', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({token:ticket})})
    .then(async r => { const data=await r.json(); if(!r.ok)throw new Error(data.detail || 'Не удалось войти'); location.replace(destination); })
    .catch(e => {const error=document.querySelector('#login-error');error.textContent=e.message;error.hidden=false;button.disabled=false;});
}
