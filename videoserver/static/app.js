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
  const query = document.getElementById('media-search')?.value.toLowerCase().trim() || '';
  const visibleItems = items.filter((item) =>
    `${item.title || ''} ${item.name || ''}`.toLowerCase().includes(query)
  );
  document.getElementById('media-count').textContent = visibleItems.length
    ? `${visibleItems.length} ${visibleItems.length === 1 ? 'Video' : 'Videos'}`
    : '';

  const mediaNames = new Set(visibleItems.map((item) => item.name));
  for (const [name, card] of mediaCards) {
    if (!mediaNames.has(name)) {
      card.element.remove();
      mediaCards.delete(name);
    }
  }

  if (!visibleItems.length) {
    mediaList.replaceChildren(makeElement(
      'p',
      'empty-state',
      query ? 'Keine passenden Videos gefunden.' : 'In deiner Mediathek sind noch keine Videos.',
    ));
    return;
  }

  const emptyState = mediaList.querySelector('.empty-state');
  if (emptyState) emptyState.remove();
  for (const item of visibleItems) {
    let card = mediaCards.get(item.name);
    if (!card) {
      const element = makeElement('article', 'media-card');
      const video = makeElement('video', 'video-player');
      video.controls = true;
      video.preload = 'metadata';
      video.hidden = true;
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
      const actions = makeElement('div', 'media-actions');
      const restoreButton = makeElement('button', 'restore-link', 'Vom Pi laden');
      restoreButton.type = 'button';
      restoreButton.addEventListener('click', () => {
        restoreButton.disabled = true;
        restoreButton.textContent = 'Wird zurückgeladen …';
        video.hidden = false;
        restoreButton.hidden = true;
        video.src = apiUrl(`media/${encodeURIComponent(item.name)}`);
        video.load();
        video.play().catch(() => {});
      });
      const link = makeElement('a', 'download-link', 'MP4 herunterladen');
      link.href = `${apiUrl(`media/${encodeURIComponent(item.name)}`)}?download=1`;
      link.download = item.name;
      actions.append(link);
      element.append(video, title, details, restoreButton, actions);
      card = {element, title, details, video, restoreButton, link};
      mediaCards.set(item.name, card);
      mediaList.insertBefore(element, mediaList.firstChild);
    }
    const cloudStatus = item.icloud_synced
      ? (item.local_available ? ' · Lokal und in iCloud Drive' : ' · Nur in iCloud Drive')
      : ' · Nur lokal';
    card.title.textContent = item.title;
    card.details.textContent =
      `${formatBytes(item.size)} · ${formatDate(item.updated_at)}${cloudStatus}`;
    card.restoreButton.hidden = item.local_available;
    if (!item.local_available) {
      card.video.hidden = true;
      card.link.classList.add('muted-link');
    } else {
      card.restoreButton.hidden = true;
      card.link.classList.remove('muted-link');
      if (!card.video.src) {
        card.video.hidden = false;
        card.video.src = apiUrl(`media/${encodeURIComponent(item.name)}`);
      }
    }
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
document.getElementById('media-search')?.addEventListener('input', () => refresh());
