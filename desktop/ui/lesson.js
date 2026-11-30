'use strict';
(() => {
  const book = $('#lesson-book'), picker = $('#lesson-select'), status = $('#lesson-status');
  const fields = ['topic','outcome','homework'];
  let current, dirty = false, busy = false, draftRevision;
  const draftKey = id => 'voicemind-lesson-draft:' + id;
  const lastDraft = 'voicemind-last-lesson-draft';
  let draftStored = false;
  function getStored(key) {
    try { return localStorage.getItem(key); } catch { return null; }
  }
  function removeDraft(id) {
    localStorage.removeItem(draftKey(id));
    if (getStored(lastDraft) === id) localStorage.removeItem(lastDraft);
  }
  function formData() {
    const data = { id: current.id, revision: draftRevision };
    for (const field of fields) data[field] = $('#lesson-' + field).value;
    return data;
  }
  function message(text) { status.textContent = text; }
  function controls() {
    picker.disabled = busy;
    $('#lesson-save').disabled = busy || !dirty || current?.role === 'student';
    $('#lesson-export').disabled = busy || dirty || !current?.revision || current?.role === 'student';
    $('#lesson-delete').disabled = busy || !current;
    $('#lesson-discard').hidden = !dirty;
    $('#lesson-discard').disabled = busy;
    for (const field of fields) $('#lesson-' + field).disabled = busy || current?.role === 'student';
  }
  async function action(fn) {
    if (busy) return;
    busy = true; controls();
    try { await fn(); } catch (err) { message(err.message); }
    finally { busy = false; controls(); }
  }
  async function load(id) {
    const item = await invoke(() => bridge.lesson(id));
    current = item; draftRevision = item.revision; picker.value = id;
    let draft;
    try { draft = JSON.parse(getStored(draftKey(id))); } catch { /* A damaged draft must not hide saved notes. */ }
    const valid = draft?.id === id && Number.isSafeInteger(draft.revision) && fields.every(key => typeof draft[key] === 'string');
    dirty = Boolean(valid && fields.some(key => draft[key] !== item[key]));
    draftStored = dirty;
    if (dirty) draftRevision = draft.revision;
    for (const field of fields) $('#lesson-' + field).value = dirty ? draft[field] : item[field];
    if (item.role === 'student') {
      message('Итоги этого урока оформляет преподаватель.');
    } else if (dirty) {
      message(draft.revision === item.revision ? 'Черновик восстановлен на этом компьютере' : 'Сохранённые итоги изменились. Сбросьте черновик и внесите правки заново, чтобы не потерять новые данные.');
    } else {
      message(item.revision ? 'Сохранено на этом компьютере' : '');
    }
  }
  async function refreshList(selectId) {
    const items = await invoke(() => bridge.lessons());
    picker.replaceChildren(...items.map(i => new Option(new Date(i.createdAt).toLocaleString('ru-RU') + (i.topic ? ' · '+i.topic.slice(0,80) : ''), i.id)));
    $('#lesson-empty').hidden = items.length > 0; $('#lesson-editor').hidden = !items.length;
    if (items.length) await load(items.some(i => i.id === selectId) ? selectId : items[0].id);
    else { current = null; dirty = false; }
  }
  book.ontoggle = () => { if (book.open && !dirty) action(() => refreshList(current?.id || getStored(lastDraft))); };
  bridge.onLessonEnded(id => {
    if (dirty || busy) return;
    book.open = true; action(() => refreshList(id));
  });
  picker.onchange = () => {
    const id = picker.value;
    if (dirty && !draftStored && !window.confirm('Черновик не сохранился. Открыть другой урок и потерять правки?')) { picker.value = current.id; return; }
    action(() => load(id));
  };
  for (const field of fields) $('#lesson-' + field).oninput = () => {
    dirty = true;
    try {
      localStorage.setItem(draftKey(current.id), JSON.stringify(formData()));
      localStorage.setItem(lastDraft, current.id);
      draftStored = true; message('Черновик на этом компьютере');
    } catch {
      draftStored = false; message('Не удалось записать черновик. Нажмите «Сохранить» перед выходом.');
    }
    controls();
  };
  $('#lesson-discard').onclick = () => action(async () => {
    if (!window.confirm('Сбросить правки и вернуться к сохранённым итогам?')) return;
    removeDraft(current.id); await load(current.id);
  });
  $('#lesson-save').onclick = () => action(async () => {
    current = await invoke(() => bridge.saveLesson(formData()));
    // Storage can be disabled even though the main process saved successfully.
    if (getStored(draftKey(current.id)) !== null) removeDraft(current.id);
    await refreshList(current.id);
  });
  $('#lesson-export').onclick = () => action(async () => {
    if (await invoke(() => bridge.exportLesson(current.id))) message('Копия сохранена. Её можно отправить ученику.');
  });
  $('#lesson-delete').onclick = () => action(async () => {
    if (await invoke(() => bridge.deleteLesson(current.id))) { removeDraft(current.id); await refreshList(); message('Урок удалён'); }
  });
})();
