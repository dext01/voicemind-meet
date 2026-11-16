'use strict';
const $ = id => document.getElementById(id);
let pc, stream;
function status(s) { $('status').textContent = s; }
async function init() {
 if (!stream) stream = await navigator.mediaDevices.getUserMedia({video:true,audio:true});
 $('self').srcObject = stream;
 if (pc) pc.close();
 pc = new RTCPeerConnection({iceServers: []});
 for (const track of stream.getTracks()) pc.addTrack(track, stream);
 pc.ontrack = e => { $('peer').srcObject = e.streams[0]; };
 pc.onconnectionstatechange = () => status('Состояние: ' + pc.connectionState);
}
async function gather() {
 if (pc.iceGatheringState !== 'complete') await new Promise((resolve,reject) => {
  const timer=setTimeout(()=>reject(new Error('Не удалось собрать сетевые адреса')),15000);
  pc.addEventListener('icegatheringstatechange',()=>{if(pc.iceGatheringState==='complete'){clearTimeout(timer);resolve();}});
 });
 $('output').value = JSON.stringify(pc.localDescription);
}
function parse(type) {
 const value = $('input').value;
 if (value.length > 100000) throw Error('Слишком длинный код');
 const data = JSON.parse(value);
 if (data.type !== type || typeof data.sdp !== 'string') throw Error('Неверный код');
 return {type:data.type,sdp:data.sdp};
}
async function run(fn) { try { await fn(); } catch(e) { status('Ошибка: ' + e.message); } }
$('start').onclick=()=>run(init);
$('offer').onclick=()=>run(async()=>{ if(!stream) throw Error('Сначала включите камеру'); if(!pc) await init(); await pc.setLocalDescription(await pc.createOffer()); await gather(); status('Отправьте приглашение другу'); });
$('answer').onclick=()=>run(async()=>{ if(!stream) throw Error('Сначала включите камеру'); await init(); await pc.setRemoteDescription(parse('offer')); await pc.setLocalDescription(await pc.createAnswer()); await gather(); status('Отправьте ответ организатору'); });
$('finish').onclick=()=>run(async()=>{if(!pc) throw Error('Сначала создайте приглашение'); await pc.setRemoteDescription(parse('answer'));});
$('stop').onclick=()=>{pc?.close();pc=null;stream?.getTracks().forEach(t=>t.stop());stream=null;$('self').srcObject=null;$('peer').srcObject=null;$('input').value='';$('output').value='';status('Звонок завершён');};
window.onbeforeunload=()=>{pc?.close();stream?.getTracks().forEach(t=>t.stop());};
