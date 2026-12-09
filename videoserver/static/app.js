const basePath = document.documentElement.dataset.basePath || '';
const apiUrl = (path) => `${basePath}/${path}`;
const mediaList = document.getElementById('media-list');
let refreshInProgress = false;
const mediaCards = new Map();

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function renderMedia(items) {
  document.getElementById('media-count').textContent = items.length
    ? `${items.length} ${items.length === 1 ? 'Video' : 'Videos'}`
    : '';

  const mediaNames = new Set(items.map((item) => item.name));
  for (const [name, card] of mediaCards) {
    if (!mediaNames.has(name)) {
      card.element.remove();
      mediaCards.delete(name);
    }
  }

  if (!items.length) {
    mediaList.replaceChildren(makeElement('p', 'empty-state', 'In deiner Mediathek sind noch keine Videos.'));
    return;
  }

  const emptyState = mediaList.querySelector('.empty-state');
  if (emptyState) emptyState.remove();
  for (const item of [...items].reverse()) {
    let card = mediaCards.get(item.name);
    if (!card) {
      const element = makeElement('article', 'media-card');
      const video = makeElement('video', 'video-player');
      video.controls = true;
      video.preload = 'metadata';
      video.src = apiUrl(`media/${encodeURIComponent(item.name)}`);
      video.addEventListener('play', async () => {
        try {
          const response = await fetch(
            apiUrl(`api/media/${encodeURIComponent(item.name)}/viewed`),
            {method: 'POST'},
          );
          if (!response.ok) throw new Error(`HTTP ${response.status}`);
        } catch (error) {
          console.error('Video-Nutzung konnte nicht gespeichert werden:', error);
        }
      });
      const title = makeElement('h3', 'media-title');
      const details = makeElement('p', 'media-details');
      const link = makeElement('a', 'download-link', 'MP4 herunterladen');
      link.href = `${apiUrl(`media/${encodeURIComponent(item.name)}`)}?download=1`;
      link.download = item.name;
      element.append(video, title, details, link);
      card = {element, title, details};
      mediaCards.set(item.name, card);
      mediaList.insertBefore(element, mediaList.firstChild);
    }
    const cloudStatus = item.icloud_synced ? ' · In iCloud Drive' : ' · Nur lokal';
    card.title.textContent = item.title;
    card.details.textContent =
      `${formatBytes(item.size)} · ${formatDate(item.updated_at)}${cloudStatus}`;
  }
}

function formatBytes(bytes) {
  if (!Number.isFinite(bytes) || bytes < 0) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = bytes;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(unitIndex ? 1 : 0)} ${units[unitIndex]}`;
}

function formatDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString('de-DE');
}

async function refresh() {
  if (refreshInProgress) return;
  refreshInProgress = true;
  try {
    const response = await fetch(apiUrl('api/status'));
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Mediathek konnte nicht geladen werden.');
    renderMedia(data.media || []);
    document.getElementById('local-storage-status').textContent =
      `Lokaler Videospeicher auf dem Pi: ${formatBytes(data.local_storage_used)} von ${formatBytes(data.local_storage_limit)} belegt.`;
  } catch (error) {
    document.getElementById('local-storage-status').textContent =
      `Verbindung fehlgeschlagen: ${error.message}`;
  } finally {
    refreshInProgress = false;
  }
}

refresh();
window.setInterval(refresh, 5000);
