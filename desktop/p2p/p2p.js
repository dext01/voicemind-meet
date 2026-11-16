'use strict';
const $ = id => document.getElementById(id);
let pc, stream, channel, generation = 0;
function status(s) { $('status').textContent = s; }
function showMessage(who, text) { const p = document.createElement('p'); p.textContent = who + ': ' + text; $('messages').append(p); }
function attachChannel(c) {
 channel = c;
 c.onopen = () => { if(channel === c) $('send').disabled = false; };
 c.onclose = () => { if(channel === c) $('send').disabled = true; };
 c.onmessage = e => { if(channel === c && typeof e.data === 'string' && e.data.length <= 4000) showMessage('Собеседник', e.data); };
}
async function init() {
 const current = ++generation;
 if (!stream) {
  const acquired = await navigator.mediaDevices.getUserMedia({video:true,audio:true});
  if (current !== generation) { acquired.getTracks().forEach(t => t.stop()); throw Error('Подключение отменено'); }
  stream = acquired;
 }
 $('self').srcObject = stream;
 channel?.close(); channel = null; $('send').disabled = true;
 pc?.close();
 pc = new RTCPeerConnection({iceServers: []});
 for (const track of stream.getTracks()) pc.addTrack(track, stream);
 pc.ontrack = e => { $('peer').srcObject = e.streams[0]; };
 pc.ondatachannel = e => { if(e.channel.label === 'chat' && !channel) attachChannel(e.channel); else e.channel.close(); };
 const connection = pc;
 connection.onconnectionstatechange = () => {
  if (pc !== connection) return;
  status(({new:'Готово к подключению',connecting:'Подключение…',connected:'Прямое соединение установлено',disconnected:'Связь прервана',failed:'Не удалось соединиться напрямую. Проверьте сеть и обменяйтесь новыми кодами.',closed:'Соединение завершено'})[connection.connectionState] || connection.connectionState);
 };
}
async function gather(connection) {
 if (connection.iceGatheringState !== 'complete') await new Promise((resolve,reject) => {
  const done = () => { if(connection.iceGatheringState === 'complete') { clearTimeout(timer); connection.removeEventListener('icegatheringstatechange',done); resolve(); } };
  const timer=setTimeout(()=>{connection.removeEventListener('icegatheringstatechange',done);reject(Error('Не удалось собрать сетевые адреса'));},15000);
  connection.addEventListener('icegatheringstatechange',done); done();
 });
 if (connection !== pc) throw Error('Подключение отменено');
 $('output').value = JSON.stringify(connection.localDescription);
}
function parse(type) {
 const value = $('input').value;
 if (value.length > 100000) throw Error('Слишком длинный код');
 let data; try { data = JSON.parse(value); } catch { throw Error('Код не распознан'); }
 if (!data || data.type !== type || typeof data.sdp !== 'string') throw Error('Неверный тип кода');
 return {type:data.type,sdp:data.sdp};
}
async function run(fn) { try { await fn(); } catch(e) { status('Ошибка: ' + e.message); } }
$('start').onclick=()=>run(async()=>{await init();status('Камера и микрофон включены');});
$('offer').onclick=()=>run(async()=>{ if(!stream) throw Error('Сначала включите камеру и микрофон'); if(!pc) await init(); if(pc.signalingState !== 'stable') throw Error('Завершите предыдущую попытку'); attachChannel(pc.createDataChannel('chat')); const connection=pc; await connection.setLocalDescription(await connection.createOffer()); await gather(connection); status('Отправьте приглашение другу'); });
$('answer').onclick=()=>run(async()=>{ const offer=parse('offer'); if(!stream) throw Error('Сначала включите камеру и микрофон'); await init(); const connection=pc; await connection.setRemoteDescription(offer); await connection.setLocalDescription(await connection.createAnswer()); await gather(connection); status('Отправьте ответ организатору'); });
$('finish').onclick=()=>run(async()=>{if(!pc || pc.signalingState !== 'have-local-offer') throw Error('Сначала создайте приглашение'); await pc.setRemoteDescription(parse('answer'));});
$('chat').onsubmit=e=>{e.preventDefault();const value=$('message').value.trim();if(!value || !channel || channel.readyState !== 'open') return; try {channel.send(value);showMessage('Вы',value);$('message').value='';}catch{status('Не удалось отправить сообщение');}};
function stop(){generation++;channel?.close();channel=null;pc?.close();pc=null;stream?.getTracks().forEach(t=>t.stop());stream=null;$('send').disabled=true;$('self').srcObject=null;$('peer').srcObject=null;$('input').value='';$('output').value='';status('Звонок завершён');}
$('stop').onclick=stop; window.onbeforeunload=stop;
