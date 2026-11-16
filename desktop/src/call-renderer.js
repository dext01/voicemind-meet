import { setupRemoteControlRender } from '@jitsi/electron-sdk/renderer';
const $ = selector => document.querySelector(selector);
let api, sharing = false, ready = false;
const status = text => { $('#status').textContent = text; };
$('#leave').onclick = () => { if (ready) api.executeCommand('hangup'); else window.meeting.close(); };
$('#share').onclick = () => api.executeCommand('toggleShareScreen');
$('#revoke').onclick = () => { window.meeting.revoke(); status('Управление отозвано. Новый доступ потребует вашего разрешения.'); };
$('#mirror').onchange = async event => {
  const result = await window.meeting.mirror(event.target.checked);
  if (!result) status('Настройку превью пока не удалось применить. Повторите после подключения.');
};
(async () => {
  const { room } = await window.meeting.settings();
  const url = new URL(room);
  const script = document.createElement('script');
  script.src = `${url.origin}/external_api.js`;
  await new Promise((resolve, reject) => {
    const finish = error => {
      clearTimeout(deadline); script.onload = null; script.onerror = null;
      if (error) { script.remove(); reject(error); } else resolve();
    };
    const deadline = setTimeout(() => finish(new Error('Сервер не загрузил интерфейс встречи за 15 секунд. Выйдите и повторите вход.')), 15000);
    script.onload = () => finish();
    script.onerror = () => finish(new Error('Сервер не загрузил интерфейс встречи. Проверьте подключение и повторите вход.'));
    document.head.append(script);
  });
  api = new window.JitsiMeetExternalAPI(url.host, {
    roomName: decodeURIComponent(url.pathname.slice(1)), jwt: url.searchParams.get('jwt') || undefined,
    parentNode: $('#conference'), width: '100%', height: '100%', lang: 'ru',
    configOverwrite: { testing: { electronUseGetDisplayMedia: true }, disableDeepLinking: true, enableClosePage: false, prejoinConfig: { enabled: true } },
    interfaceConfigOverwrite: { APP_NAME: 'VoiceMind Meet', MOBILE_APP_PROMO: false }
  });
  setupRemoteControlRender(api);
  api.addListener('videoConferenceJoined', async () => {
    ready = true; $('#share').disabled = false;
    const applied = await window.meeting.mirror(false);
    status(applied ? 'Превью без отражения. Управление доступно только после вашего разрешения; отзыв — Ctrl/Cmd + Shift + Esc.' : 'Для отключения отражения используйте переключатель превью.');
  });
  api.addListener('screenSharingStatusChanged', event => {
    sharing = event.on === true; window.meeting.sharing(sharing);
    $('#share').textContent = sharing ? 'Остановить показ' : 'Показать экран';
  });
  api.addListener('participantLeft', () => window.meeting.revoke());
  api.addListener('videoConferenceLeft', () => { sharing = false; window.meeting.sharing(false); window.meeting.close(); });
  api.addListener('readyToClose', () => window.meeting.close());
  api.addListener('errorOccurred', event => status(`Ошибка встречи: ${event.error?.message || event.type || 'проверьте подключение'}`));
  setInterval(() => { if (sharing) window.meeting.sharing(true); }, 1000);
})().catch(error => status(error.message));
