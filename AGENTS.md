# VoiceMind Meet

Самостоятельный приватный репозиторий dext01/voicemind-meet. Основная ветка main.
История начинается с разработки Meet в dext01/mac_voicemind, до a787c90 включительно.
Архив wip взят из FedorSolodkin/VoiceMind, main a610252, каталог meet.

Перед работой проверяй git status, релевантный код, тесты и docs/RESEARCH.md.
Сохраняй пользовательские изменения. Коммить только относящиеся к задаче файлы.
Изменения моделей проверяй на одном наборе русских встреч с baseline.
Фиксируй модель, версию, данные, WER, ошибки говорящих, точность поручений,
задержку и память. Синтетические результаты помечай явно.

Запуск и продукт описаны в README.md и docs/PRODUCT.md.
Проверки находятся в docs/VALIDATION.md и .github/workflows/meet.yml.
Основные команды — python -m pytest -q, python -m compileall -q meetbot scripts tools,
bash -n scripts/*.sh, VM_PASSWORD=ci-validation docker compose config --quiet.
Desktop проверяется node --test desktop/test/*.test.cjs и pnpm test:smoke из desktop.

Аудио, модели, окружения и секреты хранятся вне Git. Новая модель должна сохранять
локальную обработку и совместимость с существующими встречами.
source_checked подтверждает только наличие цитаты в указанном фрагменте текста.
Смысл поручения, ответственного и срок отдельно проверяет редактор.
Файлы wip/*.patch сохраняют незавершённые эксперименты и требуют ревью перед применением.
