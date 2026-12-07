const basePath = document.documentElement.dataset.basePath || '';
const apiUrl = (path) => `${basePath}/${path}`;
const form = document.getElementById('download-form');
const formMessage = document.getElementById('form-message');
const downloadButton = document.getElementById('download-button');
const downloadsList = document.getElementById('downloads-list');
const mediaList = document.getElementById('media-list');
const icloudMessage = document.getElementById('icloud-message');
let refreshInProgress = false;

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function renderDownloads(items) {
  document.getElementById('download-count').textContent = items.length ? `${items.length}` : '';
  downloadsList.replaceChildren();
  if (!items.length) {
    downloadsList.append(makeElement('p', 'empty-state', 'Noch keine Downloads.'));
    return;
  }

  items.forEach((item) => {
    const card = makeElement('article', 'download-item');
    const header = makeElement('div', 'download-header');
    header.append(
      makeElement('strong', 'download-title', item.title || item.url),
      makeElement('span', `status status-${item.status}`, {
        queued: 'Wartet',
        downloading: 'Lädt',
        uploading: 'Speichert in iCloud',
        done: 'Fertig',
        error: 'Fehler',
      }[item.status] || item.status),
    );
    card.append(header);

    if (item.status === 'downloading' || item.status === 'queued') {
      const progress = makeElement('progress', 'progress');
      progress.max = 100;
      if (item.status === 'downloading' && Number(item.total_bytes) > 0) {
        progress.value = Number(item.progress) || 0;
      } else {
        progress.removeAttribute('value');
      }
      card.append(progress);
      if (item.status === 'downloading') {
        const percentage = Number(item.total_bytes) > 0
          ? `${(Number(item.progress) || 0).toFixed(1)}%`
          : 'wird berechnet';
        const speed = Number(item.speed_bytes_per_second) > 0
          ? `${formatBytes(Number(item.speed_bytes_per_second))}/s`
          : 'wird berechnet';
        card.append(makeElement(
          'p',
          'download-progress-details',
          `${percentage} · ${speed} · Restzeit ${formatDuration(item.eta_seconds)}`,
        ));
      }
    }
    card.append(makeElement('p', 'download-message', item.message || ''));
    if (item.status === 'error' && item.file && !item.icloud_synced) {
      const retryButton = makeElement('button', 'retry-button', 'iCloud-Upload erneut versuchen');
      retryButton.type = 'button';
      retryButton.addEventListener('click', () => retryIcloudUpload(item.id, retryButton));
      card.append(retryButton);
    }
    downloadsList.append(card);
  });
}

function renderMedia(items) {
  document.getElementById('media-count').textContent = items.length
    ? `${items.length} ${items.length === 1 ? 'Video' : 'Videos'}`
    : '';
  mediaList.replaceChildren();
  if (!items.length) {
    mediaList.append(makeElement('p', 'empty-state', 'In deiner Mediathek sind noch keine Videos.'));
    return;
  }

  items.forEach((item) => {
    const card = makeElement('article', 'media-card');
    const video = makeElement('video', 'video-player');
    video.controls = true;
    video.preload = 'metadata';
    video.src = apiUrl(`media/${encodeURIComponent(item.name)}`);

    const title = makeElement('h3', 'media-title', item.title);
    const cloudStatus = item.icloud_synced ? ' · In iCloud Drive' : ' · Nur lokal';
    const details = makeElement('p', 'media-details', `${formatBytes(item.size)} · ${formatDate(item.updated_at)}${cloudStatus}`);
    const link = makeElement('a', 'download-link', 'MP4 herunterladen');
    link.href = `${apiUrl(`media/${encodeURIComponent(item.name)}`)}?download=1`;
    link.download = item.name;

    card.append(video, title, details, link);
    mediaList.append(card);
  });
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

function formatDuration(seconds) {
  if (seconds === null || seconds === undefined || seconds === ''
    || !Number.isFinite(Number(seconds)) || Number(seconds) < 0) {
    return 'wird berechnet';
  }
  const remaining = Math.ceil(Number(seconds));
  const hours = Math.floor(remaining / 3600);
  const minutes = Math.floor((remaining % 3600) / 60);
  const restSeconds = remaining % 60;
  if (hours) return `${hours} Std. ${minutes} Min.`;
  if (minutes) return `${minutes} Min. ${restSeconds} Sek.`;
  return `${restSeconds} Sek.`;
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
    if (!response.ok) throw new Error(data.error || 'Status konnte nicht geladen werden.');
    renderDownloads(data.downloads || []);
    renderMedia(data.media || []);
    document.getElementById('local-storage-status').textContent =
      `Lokaler Videospeicher auf dem Pi: ${formatBytes(data.local_storage_used)} von ${formatBytes(data.local_storage_limit)} belegt.`;
    renderIcloud(data.icloud_configured, data.icloud_auth_pending);
  } catch (error) {
    formMessage.textContent = `Verbindung fehlgeschlagen: ${error.message}`;
    formMessage.classList.add('error-message');
  } finally {
    refreshInProgress = false;
  }
}

function renderIcloud(configured, authPending) {
  const setupForm = document.getElementById('icloud-setup-form');
  const verifyForm = document.getElementById('icloud-verify-form');
  document.getElementById('icloud-status').textContent = configured
    ? authPending
      ? 'Apple-Bestätigung ausstehend. Schließe die Anmeldung ab, um iCloud-Uploads fortzusetzen.'
      : 'Verbunden. Fertige Videos werden in iCloud Drive im Ordner „Video Server“ gespeichert.'
    : 'Noch nicht verbunden. Verbinde deine Apple-ID, damit Videos in iCloud Drive gespeichert werden.';
  setupForm.hidden = authPending;
  verifyForm.hidden = !authPending;
}

async function retryIcloudUpload(downloadId, button) {
  button.disabled = true;
  try {
    const response = await fetch(apiUrl(`api/icloud/upload/${encodeURIComponent(downloadId)}`), {method: 'POST'});
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Der iCloud-Upload konnte nicht gestartet werden.');
    await refresh();
  } catch (error) {
    button.disabled = false;
    formMessage.textContent = error.message;
    formMessage.classList.add('error-message');
  }
}

document.getElementById('icloud-setup-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  icloudMessage.textContent = 'Anmeldung bei Apple wird gestartet …';
  icloudMessage.classList.remove('error-message');
  try {
    const response = await fetch(apiUrl('api/icloud/setup'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({
        apple_id: document.getElementById('apple-id').value.trim(),
        password: document.getElementById('apple-password').value,
      }),
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'iCloud-Anmeldung fehlgeschlagen.');
    document.getElementById('apple-password').value = '';
    document.getElementById('icloud-prompt').textContent = data.prompt || 'Apple-Bestätigungscode';
    icloudMessage.textContent = data.needs_2fa
      ? 'Apple hat einen Bestätigungscode angefordert. Gib ihn hier ein.'
      : 'iCloud Drive ist verbunden.';
    renderIcloud(!data.needs_2fa, data.needs_2fa);
    await refresh();
  } catch (error) {
    icloudMessage.textContent = error.message;
    icloudMessage.classList.add('error-message');
  }
});

document.getElementById('icloud-verify-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  icloudMessage.textContent = 'Bestätigung wird geprüft …';
  icloudMessage.classList.remove('error-message');
  try {
    const response = await fetch(apiUrl('api/icloud/verify'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({code: document.getElementById('icloud-code').value.trim()}),
    });
    const data = await response.json();
    if (!response.ok || !data.ok) throw new Error(data.error || 'Bestätigung fehlgeschlagen.');
    document.getElementById('icloud-code').value = '';
    if (data.needs_2fa) {
      document.getElementById('icloud-prompt').textContent = data.prompt || 'Apple-Bestätigungscode';
      icloudMessage.textContent = data.error || 'Apple benötigt eine weitere Bestätigung.';
      renderIcloud(false, true);
    } else {
      icloudMessage.textContent = 'iCloud Drive ist verbunden.';
      renderIcloud(true, false);
    }
    await refresh();
  } catch (error) {
    icloudMessage.textContent = error.message;
    icloudMessage.classList.add('error-message');
  }
});

form.addEventListener('submit', async (event) => {
  event.preventDefault();
  formMessage.textContent = '';
  formMessage.classList.remove('error-message');
  downloadButton.disabled = true;
  try {
    const response = await fetch(apiUrl('api/download'), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({url: document.getElementById('video-url').value.trim()}),
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Der Download konnte nicht gestartet werden.');
    form.reset();
    formMessage.textContent = 'Download gestartet. Du findest den Fortschritt unten.';
    await refresh();
  } catch (error) {
    formMessage.textContent = error.message;
    formMessage.classList.add('error-message');
  } finally {
    downloadButton.disabled = false;
  }
});

refresh();
window.setInterval(refresh, 3000);
