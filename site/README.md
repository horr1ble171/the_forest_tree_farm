# Forest Farm

Одностраничный сайт на Astro и TypeScript. Framer Motion отвечает за появление элементов, WebGL 2 рисует фон. Кнопка скачивания ведёт прямо к файлу `ForestFarm.exe` в релизе `v1.0.1` на GitHub.

## Локальный запуск

Понадобится Node.js 24 с npm. В папке с этим файлом выполните

```sh
npm ci
npm run dev
```

Для проверки и предпросмотра готовой страницы выполните

```sh
npm run check
npm run build
npm run preview
```

## Vercel

В [настройках проекта Vercel](https://vercel.com/docs/monorepos) укажите в **Root Directory** папку с этим файлом. Если импортируете общий репозиторий приложения, выберите `site`. Если загрузили исходники сайта в отдельный репозиторий, оставьте корневую папку.

Файл `vercel.json` задаёт сборку Astro через `npm ci` и `npm run build`. Готовая страница находится в `dist`. Переменные окружения и серверный адаптер не требуются.

При смене релиза обновите `version` в `src/pages/index.astro`. Скриншот окна находится в `public/forest-farm-window.webp`.
