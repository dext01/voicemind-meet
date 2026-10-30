'use strict';
document.querySelector('#login-form').addEventListener('submit', async e => {
  e.preventDefault(); const form=e.target, button=form.querySelector('button'), error=document.querySelector('#login-error');
  error.hidden=true;button.disabled=true;
  try {
    const response=await fetch('/api/session',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:form.elements.password.value})});
    const data=await response.json();
    if(!response.ok) throw new Error(typeof data.detail==='string'?data.detail:'Не удалось войти');
    form.reset();location.replace('/');
  } catch(ex) {error.textContent=ex.message;error.hidden=false;button.disabled=false;}
});
