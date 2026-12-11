const basePath = document.documentElement.dataset.basePath || '';
const apiUrl = (path) => `${basePath}/${path}`;
const mediaList = document.getElementById('media-list');
let refreshInProgress = false;
const mediaCards = new Map();
let currentItems = [];
let renderedMediaSignature = '';

function makeElement(tag, className, text) {
  const element = document.createElement(tag);
  if (className) element.className = className;
  if (text !== undefined) element.textContent = text;
  return element;
}

function safeImageUrl(value) {
  try {
    const url = new URL(value, window.location.href);
    return ['http:', 'https:'].includes(url.protocol) ? url.href : '';
  } catch {
    return '';
  }
}

function playMedia(item) {
  const card = mediaCards.get(item.name);
  if (!card) return;
  card.element.scrollIntoView({behavior: 'smooth', block: 'center'});
  if (!item.local_available) {
    card.restoreButton.click();
    return;
  }
  card.video.hidden = false;
  if (!card.video.src) {
    card.video.src = apiUrl(`media/${encodeURIComponent(item.name)}`);
    card.video.load();
  }
  card.video.play().catch(() => {});
}

function renderMediaHome(items, query) {
  const home = document.getElementById('media-home');
  home.replaceChildren();
  home.hidden = Boolean(query) || !items.length;
  if (home.hidden) return;

  const newest = items[0];
  const hero = makeElement('section', 'featured');
  const heroImage = safeImageUrl(newest.thumbnail);
  if (heroImage) {
    const image = makeElement('img', 'featured-image');
    image.src = heroImage;
    image.alt = '';
    hero.append(image);
  }
  const content = makeElement('div', 'featured-content');
  content.append(
    makeElement('p', 'eyebrow', 'Neu in deiner Mediathek'),
    makeElement('h2', '', newest.title),
    makeElement('p', '', newest.series
      ? `${newest.series}${newest.season ? ` · Staffel ${newest.season}` : ''}${newest.episode ? ` · Folge ${newest.episode}` : ''}`
      : (newest.description || 'Bereit zum Anschauen.')),
  );
  const playButton = makeElement('button', '', 'Jetzt ansehen');
  playButton.type = 'button';
  playButton.addEventListener('click', () => playMedia(newest));
  content.append(playButton);
  hero.append(content);
  home.append(hero);

  const addRow = (title, itemsForRow, subtitle, action) => {
    if (!itemsForRow.length) return;
    const section = makeElement('section', 'media-home-section');
    const heading = makeElement('div', 'row-heading');
    heading.append(makeElement('h3', '', title), makeElement('span', '', subtitle));
    const cards = makeElement('div', 'home-cards');
    itemsForRow.forEach((item) => {
      const card = makeElement('button', 'home-card');
      card.type = 'button';
      const imageUrl = safeImageUrl(item.thumbnail);
      if (imageUrl) {
        const image = makeElement('img');
        image.src = imageUrl;
        image.alt = '';
        card.append(image);
      } else {
        card.append(makeElement('span', 'poster-fallback', '▶'));
      }
      const copy = makeElement('span', 'home-card-copy');
      copy.append(
        makeElement('strong', '', item.title),
        makeElement('small', '', item.episode_count
          ? `${item.episode_count} ${item.episode_count === 1 ? 'Folge' : 'Folgen'}`
          : (item.series || 'Film')),
      );
      card.append(copy);
      card.addEventListener('click', () => action(item));
      cards.append(card);
    });
    section.append(heading, cards);
    home.append(section);
  };

  addRow('Neu hinzugefügt', items.slice(0, 5), `${Math.min(items.length, 5)} Titel`, playMedia);
  const episodes = items.filter((item) => item.series);
  const seriesNames = [...new Set(episodes.map((item) => item.series))];
  addRow('Serien', seriesNames.map((name) => {
    const showEpisodes = episodes.filter((item) => item.series === name);
    return {...showEpisodes[0], title: name, series: '', episode_count: showEpisodes.length};
  }), `${seriesNames.length} Serien`, (item) => {
    const search = document.getElementById('media-search');
    search.value = item.title;
    renderMedia(items);
    document.getElementById('media-list').scrollIntoView({behavior: 'smooth'});
  });
  const films = items.filter((item) => !item.series);
  addRow('Filme', films.slice(0, 10), `${films.length} Filme`, playMedia);
}

function renderMedia(items) {
  currentItems = items;
  const query = document.getElementById('media-search')?.value.toLowerCase().trim() || '';
  const visibleItems = items.filter((item) =>
    `${item.title || ''} ${item.name || ''} ${item.series || ''} ${item.season || ''} ${item.episode || ''}`
      .toLowerCase().includes(query)
  );
  const signature = `${query}|${JSON.stringify(items)}`;
  if (signature === renderedMediaSignature) return;
  renderedMediaSignature = signature;
  renderMediaHome(items, query);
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

  const groups = new Map();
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
      let card;
      restoreButton.addEventListener('click', () => {
        if (card.restoring) return;
        card.restoring = true;
        restoreButton.disabled = true;
        restoreButton.textContent = 'Wird zurückgeladen …';
        video.hidden = false;
        restoreButton.hidden = true;
        video.src = apiUrl(`media/${encodeURIComponent(item.name)}`);
        video.load();
        video.play().catch(() => {});
      });
      video.addEventListener('error', () => {
        if (!card.restoring) return;
        card.restoring = false;
        restoreButton.hidden = false;
        restoreButton.disabled = false;
        restoreButton.textContent = 'Erneut versuchen';
      });
      const link = makeElement('a', 'download-link', 'MP4 herunterladen');
      link.href = `${apiUrl(`media/${encodeURIComponent(item.name)}`)}?download=1`;
      link.download = item.name;
      actions.append(link);
      element.append(video, title, details, restoreButton, actions);
      card = {element, title, details, video, restoreButton, link, restoring: false};
      mediaCards.set(item.name, card);
    }
    const cloudStatus = item.icloud_synced
      ? (item.local_available ? ' · Lokal und in iCloud Drive' : ' · Nur in iCloud Drive')
      : ' · Nur lokal';
    card.title.textContent = item.title;
    const episodeLabel = item.series
      ? `${item.series}${item.season ? ` · Staffel ${item.season}` : ''}${item.episode ? ` · Folge ${item.episode}` : ''}`
      : 'Film';
    card.details.textContent =
      `${episodeLabel} · ${formatBytes(item.size)} · ${formatDate(item.updated_at)}${cloudStatus}`;
    card.restoreButton.hidden = item.local_available;
    if (!item.local_available) {
      card.video.hidden = true;
      card.link.classList.add('muted-link');
    } else {
      card.restoreButton.hidden = true;
      card.restoreButton.disabled = false;
      card.restoreButton.textContent = 'Vom Pi laden';
      card.restoring = false;
      card.link.classList.remove('muted-link');
      if (!card.video.src) {
        card.video.hidden = false;
        card.video.src = apiUrl(`media/${encodeURIComponent(item.name)}`);
      }
    }
    const groupName = item.series ? item.series : 'Filme';
    if (!groups.has(groupName)) {
      const section = makeElement('section', 'series-group');
      const heading = makeElement('h3', 'series-heading', groupName);
      const cards = makeElement('div', 'media-list series-episodes');
      section.append(heading, cards);
      groups.set(groupName, {section, cards, episodes: []});
    }
    groups.get(groupName).episodes.push({item, element: card.element});
  }

  const sections = [];
  for (const [name, group] of groups) {
    if (name !== 'Filme') {
      group.episodes.sort((left, right) =>
        Number(left.item.season || 0) - Number(right.item.season || 0)
        || Number(left.item.episode || 0) - Number(right.item.episode || 0)
      );
    }
    group.episodes.forEach(({element}) => group.cards.append(element));
    sections.push(group.section);
  }
  mediaList.replaceChildren(...sections);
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
document.getElementById('media-search')?.addEventListener('input', () => {
  if (currentItems.length) renderMedia(currentItems);
  else refresh();
});
