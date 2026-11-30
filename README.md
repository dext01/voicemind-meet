# VoiceMind Meet

Настольное приложение для занятия один на один. Преподаватель создаёт встречу, показывает экран и может на срок до пяти минут передать ученику мышь и клавиатуру. После звонка итоги и домашнее задание сохраняются на компьютере преподавателя.

## Скачать 0.4.1

| Компьютер | Сборка | Запуск |
|---|---|---|
| Mac с Apple Silicon, включая M5 | [Скачать ZIP для Mac](https://github.com/dext01/voicemind-meet/releases/download/v0.4.1/VoiceMind-Meet-0.4.1-Mac-Apple-Silicon.zip) | Распакуйте в Finder и перенесите VoiceMind Meet в «Программы». |
| Windows x64 | [Скачать ZIP для Windows](https://github.com/dext01/voicemind-meet/releases/download/v0.4.1/VoiceMind-Meet-0.4.1-Windows-x64.zip) | Нажмите «Извлечь все». Запустите VoiceMind Meet.exe из распакованной папки рядом с resources. |

[Последний релиз](https://github.com/dext01/voicemind-meet/releases/latest) · [Первое занятие](docs/desktop/CLASSROOM.md) · [Все выпуски](https://github.com/dext01/voicemind-meet/releases)

Это пилотная версия. Mac-сборка имеет локальную подпись без нотарификации Apple, Windows-сборка — без подписи издателя. Два клиента прошли проверку на Mac с искусственными устройствами. Ввод в настоящий OneNote между физическими Mac и Windows остаётся отдельной проверкой. [Отчёт о проверке 0.4.1](docs/desktop/AUDIT-0.4.1.md)

## Первый звонок

1. Откройте приложение на обоих компьютерах. Организатор нажимает «Новый разговор» и отправляет ссылку ученику. Оба выбирают «Войти во встречу».
2. Для работы в OneNote преподаватель показывает весь экран. Ученик нажимает «Попросить управление». Преподаватель видит запрос и может отозвать доступ плавающей кнопкой.
3. После звонка откройте «Итоги занятий», сохраните задание и при необходимости экспортируйте копию в TXT.

В версии 0.4.1 встречи по умолчанию проходят через публичный Jitsi. Список доверенных серверов задаётся администратором через конфигурацию процесса или локального ядра. Прямой WebRTC-звонок без серверов доступен как отдельный эксперимент в исходниках.

## Что есть в репозитории

| Направление | Где начать |
|---|---|
| Приложение для Mac и Windows | [Клиент Electron и команды разработки](desktop/README.md) · [Спецификация](docs/desktop/SPEC.md) · [Архитектура](docs/desktop/ARCHITECTURE.md) |
| Прямой звонок без Jitsi | [P2P-эксперимент](desktop/p2p/README.md) с ручным обменом приглашением и ответом. Есть аудио, видео и чат. Устройствам нужен прямой сетевой маршрут. |
| Собственная инфраструктура | [Развёртывание Jitsi](deploy/jitsi/README.md) |
| Локальный протоколист | [Установка и запуск](docs/LOCAL-PILOT.md) · [Границы пилота](docs/PILOT.md) · [Проверки ядра](docs/VALIDATION.md) |
| Исследование продукта | [Бизнес-гипотеза](docs/BUSINESS-HYPOTHESIS.md) · [Word-версия](docs/Бизнес-гипотеза%20VoiceMind%20Meet.docx) · [Исследования ИИ](docs/RESEARCH.md) |
| История разработки | [Журнал передачи проекта](HANDOFF.md) · [Сохранённые экспериментальные патчи](wip/) · [Сторонние компоненты](docs/THIRD_PARTY.md) |

## Разработка и ветки

`main` объединяет клиент, протоколист и документацию. Тег [v0.4.1](https://github.com/dext01/voicemind-meet/tree/v0.4.1) фиксирует выпуск. В [codex/desktop-basic](https://github.com/dext01/voicemind-meet/tree/codex/desktop-basic) сохранена линия разработки desktop. Сборки прежних версий доступны в [архиве пилотных выпусков](https://github.com/dext01/voicemind-meet/releases/tag/archive-desktop-through-0.4.0).

Для клиента нужны Node.js 24 и pnpm 11.25.0.

```sh
cd desktop
pnpm install --frozen-lockfile
pnpm build
pnpm test
pnpm start
```

[Проверки Desktop на macOS и Windows](https://github.com/dext01/voicemind-meet/actions/workflows/desktop.yml) · [Проверки Python-ядра](https://github.com/dext01/voicemind-meet/actions/workflows/meet.yml)
