'use strict';
window.screenPicker.sources().then(sources => {
  for (const source of sources) {
    const button = document.createElement('button');
    const image = document.createElement('img'); image.src = source.thumbnail; image.alt = '';
    const name = document.createElement('span'); name.textContent = source.name;
    button.append(image, name); button.onclick = () => window.screenPicker.choose(source.id);
    document.querySelector('#sources').append(button);
  }
});
document.querySelector('#cancel').onclick = () => window.screenPicker.choose(null);
