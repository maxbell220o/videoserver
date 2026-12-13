const basePath = document.documentElement.dataset.basePath || '';
const apiUrl = (path) => `${basePath}/${path}`;
const form = document.getElementById('download-form');
const formMessage = document.getElementById('form-message');
const downloadButton = document.getElementById('download-button');
const downloadsList = document.getElementById('downloads-list');
const adminMediaList = document.getElementById('admin-media');
const icloudMessage = document.getElementById('icloud-message');
const mediaMessage = document.getElementById('media-message');
let refreshInProgress = false;
let currentMedia = [];
let renderedMediaSignature = '';

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function renderDownloads(items) {
  const activeStatuses = new Set(['queued', 'downloading', 'compressing', 'uploading', 'deleting']);
  const activeItems = items.filter((item) => activeStatuses.has(item.status));
  document.getElementById('download-count').textContent = activeItems.length
    ? `${activeItems.length} aktiv`
    : '';
  downloadsList.replaceChildren();
  if (!activeItems.length) {
    downloadsList.append(makeElement('p', 'empty-state', 'Zurzeit laufen keine Downloads.'));
    return;
  }

  activeItems.forEach((item) => {
    const card = makeElement('article', 'download-item');
    const header = makeElement('div', 'download-header');
    header.append(
      makeElement('strong', 'download-title', item.title || item.url),
      makeElement('span', `status status-${item.status}`, {
        queued: 'Wartet',
        downloading: 'Lädt',
        compressing: 'Komprimiert Video',
        uploading: 'Lädt in iCloud hoch',
        deleting: 'Wird gelöscht',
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
    downloadsList.append(card);
  });
}

function renderMedia(items) {
  currentMedia = items;
  const query = document.getElementById('admin-media-search').value.toLowerCase().trim();
  const visibleItems = items.filter((item) =>
    `${item.title || ''} ${item.name || ''} ${item.series || ''} ${item.season || ''} ${item.episode || ''}`
      .toLowerCase().includes(query)
  );
  const signature = `${query}|${JSON.stringify(items)}`;
  if (signature === renderedMediaSignature) return;
  renderedMediaSignature = signature;
  document.getElementById('admin-media-count').textContent = visibleItems.length
    ? `${visibleItems.length} Titel`
    : '';
  adminMediaList.replaceChildren();
  if (!visibleItems.length) {
    adminMediaList.append(makeElement(
      'p',
      'empty-state',
      query ? 'Keine passenden Titel gefunden.' : 'Noch keine Videos in der Mediathek.',
    ));
    return;
  }

  visibleItems.forEach((item) => {
    const card = makeElement('article', 'admin-media-card');
    const header = makeElement('header', 'admin-media-header');
    const titleBlock = makeElement('div');
    titleBlock.append(
      makeElement('p', 'eyebrow', item.series ? 'Serie' : 'Film'),
      makeElement('h3', '', item.title || item.name),
    );
    const location = item.icloud_synced
      ? (item.local_available ? 'Auf dem Pi und in iCloud' : 'Nur in iCloud')
      : 'Nur auf dem Pi';
    header.append(
      titleBlock,
      makeElement('span', 'media-location', location),
    );

    const form = makeElement('form', 'metadata-form admin-metadata-form');
    const addField = (labelText, name, value, multiline, inputType) => {
      const label = makeElement(
        'label',
        multiline ? 'metadata-field metadata-field-wide' : 'metadata-field',
      );
      label.append(makeElement('span', '', labelText));
      const input = makeElement(multiline ? 'textarea' : 'input');
      input.name = name;
      input.value = value || '';
      if (!multiline && inputType) input.type = inputType;
      if (inputType === 'number') {
        input.min = '0';
        input.max = '99';
        input.step = '1';
      }
      if (multiline) input.rows = 3;
      label.append(input);
      form.append(label);
    };
    addField('Titel', 'title', item.title);
    addField('Serie', 'series', item.series);
    addField('Staffel', 'season', item.season);
    addField('Folge', 'episode', item.episode);
    addField('Kanal / Quelle', 'channel', item.channel);
    addField('Erscheinungsdatum', 'release_date', item.release_date);
    addField('Mindestalter (0–99; leer = unbekannt)', 'age_rating', item.age_rating, false, 'number');
    addField('Titelbild-URL', 'thumbnail', item.thumbnail);
    addField('Beschreibung', 'description', item.description, true);

    const actions = makeElement('div', 'metadata-actions');
    const saveButton = makeElement('button', '', 'Metadaten speichern');
    saveButton.type = 'submit';
    const deleteButton = makeElement('button', 'delete-video-button', 'Video endgültig löschen');
    deleteButton.type = 'button';
    deleteButton.addEventListener('click', () => deleteVideo(item, deleteButton));
    actions.append(saveButton, deleteButton);
    form.append(actions);
    form.addEventListener('submit', (event) => {
      event.preventDefault();
      saveMediaMetadata(item, form, saveButton);
    });
    card.append(header, makeElement(
      'p',
      'admin-media-details',
      `${item.name} · ${formatBytes(item.size)} · ${formatDate(item.updated_at)}`,
    ), form);

    if (item.status === 'error' && item.download_id && item.local_available && !item.icloud_synced) {
      const retryButton = makeElement('button', 'retry-button', 'iCloud-Upload erneut versuchen');
      retryButton.type = 'button';
      retryButton.addEventListener('click', () => retryIcloudUpload(item.download_id, retryButton));
      card.append(retryButton);
    }
    adminMediaList.append(card);
  });
}

function formatDate(value) {
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleDateString('de-DE');
}

function formatBytes(bytes) {
  if (!Number.isFinite(Number(bytes)) || Number(bytes) < 0) return '';
  const units = ['B', 'KB', 'MB', 'GB', 'TB'];
  let value = Number(bytes);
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

async function refresh() {
  if (refreshInProgress) return;
  refreshInProgress = true;
  try {
    const response = await fetch(apiUrl('api/admin/status'));
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Status konnte nicht geladen werden.');
    renderDownloads(data.downloads || []);
    renderMedia(data.media || []);
    document.getElementById('local-storage-status').textContent =
      `Lokaler Videospeicher auf dem Pi: ${formatBytes(data.local_storage_used)} von ${formatBytes(data.local_storage_limit)} belegt.`;
    renderIcloud(data.icloud_configured, data.icloud_auth_pending);
  } catch (error) {
    formMessage.textContent = error.message;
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
  mediaMessage.textContent = '';
  mediaMessage.classList.remove('error-message');
  try {
    const response = await fetch(
      apiUrl(`api/icloud/upload/${encodeURIComponent(downloadId)}`),
      {method: 'POST'},
    );
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || 'Der iCloud-Upload konnte nicht gestartet werden.');
    await refresh();
  } catch (error) {
    button.disabled = false;
    mediaMessage.textContent = error.message;
    mediaMessage.classList.add('error-message');
  }
}

async function saveMediaMetadata(item, editor, button) {
  button.disabled = true;
  mediaMessage.textContent = '';
  mediaMessage.classList.remove('error-message');
  try {
    const response = await fetch(
      apiUrl(`api/media/${encodeURIComponent(item.name)}/metadata`),
      {
        method: 'PATCH',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify(Object.fromEntries(new FormData(editor).entries())),
      },
    );
    const data = await response.json();
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Metadaten konnten nicht gespeichert werden.');
    }
    mediaMessage.textContent = 'Metadaten gespeichert.';
    await refresh();
  } catch (error) {
    mediaMessage.textContent = error.message;
    mediaMessage.classList.add('error-message');
  } finally {
    button.disabled = false;
  }
}

async function deleteVideo(item, button) {
  const targetDescription = item.icloud_synced
    ? 'die lokale Datei und die iCloud-Kopie'
    : 'die lokale Videodatei';
  if (!window.confirm(`Soll ${targetDescription} von „${item.title || item.file}“ endgültig gelöscht werden?`)) {
    return;
  }

  button.disabled = true;
  mediaMessage.textContent = '';
  mediaMessage.classList.remove('error-message');
  try {
    const response = await fetch(
      apiUrl(`api/media/${encodeURIComponent(item.name)}`),
      {method: 'DELETE'},
    );
    const data = await response.json();
    if (!response.ok || !data.ok) {
      throw new Error(data.error || 'Das Video konnte nicht gelöscht werden.');
    }
    mediaMessage.textContent = data.message || 'Video gelöscht.';
    await refresh();
  } catch (error) {
    button.disabled = false;
    mediaMessage.textContent = error.message;
    mediaMessage.classList.add('error-message');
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

document.getElementById('admin-media-search').addEventListener('input', () => {
  renderMedia(currentMedia);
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
    formMessage.textContent = 'Download gestartet. Der Fortschritt wird unten angezeigt.';
    await refresh();
  } catch (error) {
    formMessage.textContent = error.message;
    formMessage.classList.add('error-message');
  } finally {
    downloadButton.disabled = false;
  }
});

refresh();
window.setInterval(refresh, 10000);
