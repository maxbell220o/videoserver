const basePath = document.documentElement.dataset.basePath || '';
const apiUrl = (path) => `${basePath}/${path}`;
const mediaList = document.getElementById('media-list');
const mediaHome = document.getElementById('media-home');
const mediaLibrary = document.getElementById('media-library');
const detailPage = document.getElementById('detail-page');
const detailContent = document.getElementById('detail-content');
let refreshInProgress = false;
const mediaCards = new Map();
let currentItems = [];
let renderedMediaSignature = '';
let renderedDetailSignature = '';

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

function openMediaDetail(item) {
  if (item) window.location.hash = `video/${encodeURIComponent(item.name)}`;
}

function openSeriesDetail(name) {
  window.location.hash = `series/${encodeURIComponent(name)}`;
}

function renderDetail(type, value) {
  mediaHome.hidden = true;
  mediaLibrary.hidden = true;
  detailPage.hidden = false;
  let signature;

  if (type === 'video') {
    const item = currentItems.find((entry) => entry.name === value);
    if (!item) {
      signature = `missing-video:${value}`;
      if (signature === renderedDetailSignature) return;
      renderedDetailSignature = signature;
      detailContent.replaceChildren(makeElement('p', 'empty-state', 'Dieses Video ist nicht in der Mediathek verfügbar.'));
      return;
    }

    signature = `video:${JSON.stringify({
      name: item.name, title: item.title, series: item.series, season: item.season,
      episode: item.episode, description: item.description, thumbnail: item.thumbnail,
      channel: item.channel, release_date: item.release_date,
    })}`;
    if (signature === renderedDetailSignature) return;
    renderedDetailSignature = signature;

    const page = makeElement('div', 'detail-content');
    const hero = makeElement('section', 'detail-hero');
    const imageUrl = safeImageUrl(item.thumbnail);
    if (imageUrl) {
      const image = makeElement('img', 'detail-image');
      image.src = imageUrl;
      image.alt = '';
      image.loading = 'lazy';
      hero.append(image);
    }
    const copy = makeElement('div', 'detail-copy');
    const isEpisode = Boolean(item.series);
    copy.append(
      makeElement('p', 'eyebrow', isEpisode ? 'Folge' : 'Film'),
      makeElement('h2', '', item.title),
    );
    if (isEpisode) {
      copy.append(makeElement(
        'p',
        'detail-series',
        `${item.series}${item.season ? ` · Staffel ${item.season}` : ''}${item.episode ? ` · Folge ${item.episode}` : ''}`,
      ));
    }
    copy.append(
      makeElement('p', 'detail-description', item.description || 'Für diesen Titel ist keine Beschreibung hinterlegt.'),
      makeElement('p', 'detail-meta', [
        item.release_date,
        item.channel ? `Quelle: ${item.channel}` : '',
        item.age_rating === '0'
          ? 'Ohne Altersbeschränkung'
          : (item.age_rating ? `Ab ${item.age_rating} Jahren` : ''),
      ].filter(Boolean).join(' · ')),
    );
    const watchButton = makeElement('button', 'watch-button', '▶  Ansehen');
    watchButton.type = 'button';
    const downloadLink = makeElement('a', 'download-link detail-download-link', 'MP4 herunterladen');
    downloadLink.href = `${apiUrl(`media/${encodeURIComponent(item.name)}`)}?download=1`;
    downloadLink.download = item.name;
    const detailActions = makeElement('div', 'detail-actions');
    detailActions.append(watchButton, downloadLink);
    const playbackStatus = makeElement('p', 'playback-status', '');
    playbackStatus.setAttribute('role', 'status');
    copy.append(detailActions, playbackStatus);
    hero.append(copy);

    const video = makeElement('video', 'detail-video');
    video.controls = true;
    video.preload = 'none';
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
    video.addEventListener('error', () => {
      playbackStatus.textContent = 'Das Video konnte nicht geladen werden. Prüfe die iCloud-Verbindung oder den Speicherplatz.';
    });
    watchButton.addEventListener('click', () => {
      const ageRating = Number(item.age_rating);
      if (
        item.age_rating
        && Number.isFinite(ageRating)
        && ageRating > 0
        && !window.confirm(`Dieser Titel ist ab ${ageRating} Jahren freigegeben. Möchtest du trotzdem fortfahren?`)
      ) {
        return;
      }
      playbackStatus.textContent = item.local_available
        ? 'Video wird geladen …'
        : 'Video wird aus iCloud auf den Pi zurückgeholt …';
      video.hidden = false;
      if (!video.src) {
        video.src = apiUrl(`media/${encodeURIComponent(item.name)}`);
        video.load();
      }
      video.play().catch(() => {
        playbackStatus.textContent = 'Drücke im Player auf Wiedergabe, sobald das Video bereit ist.';
      });
    });
    page.append(hero, video);
    detailContent.replaceChildren(page);
    return;
  }

  const episodes = currentItems
    .filter((item) => item.series === value)
    .sort((left, right) =>
      Number(left.season || 0) - Number(right.season || 0)
      || Number(left.episode || 0) - Number(right.episode || 0)
    );
  signature = `series:${value}:${JSON.stringify(episodes.map((item) => ({
    name: item.name, title: item.title, season: item.season, episode: item.episode,
    description: item.description, thumbnail: item.thumbnail,
  })))}`;
  if (signature === renderedDetailSignature) return;
  renderedDetailSignature = signature;
  if (!episodes.length) {
    detailContent.replaceChildren(makeElement('p', 'empty-state', 'Diese Serie ist nicht in der Mediathek verfügbar.'));
    return;
  }

  const page = makeElement('div', 'detail-content');
  const first = episodes[0];
  const hero = makeElement('section', 'detail-hero');
  const imageUrl = safeImageUrl(first.thumbnail);
  if (imageUrl) {
    const image = makeElement('img', 'detail-image');
    image.src = imageUrl;
    image.alt = '';
    image.loading = 'lazy';
    hero.append(image);
  }
  const copy = makeElement('div', 'detail-copy');
  copy.append(
    makeElement('p', 'eyebrow', 'Serie'),
    makeElement('h2', '', value),
    makeElement('p', 'detail-description', first.description || 'Alle verfügbaren Folgen dieser Serie.'),
  );
  const firstEpisodeButton = makeElement('button', 'watch-button', '▶  Erste Folge ansehen');
  firstEpisodeButton.type = 'button';
  firstEpisodeButton.addEventListener('click', () => openMediaDetail(first));
  copy.append(firstEpisodeButton);
  hero.append(copy);
  page.append(hero);

  const seasonGroups = new Map();
  episodes.forEach((item) => {
    const season = item.season || 'Ohne Staffel';
    if (!seasonGroups.has(season)) seasonGroups.set(season, []);
    seasonGroups.get(season).push(item);
  });
  for (const [season, seasonEpisodes] of seasonGroups) {
    const section = makeElement('section', 'detail-season');
    section.append(makeElement('h3', '', season === 'Ohne Staffel' ? season : `Staffel ${season}`));
    const episodeList = makeElement('div', 'detail-episodes');
    seasonEpisodes.forEach((item) => {
      const episode = makeElement('button', 'detail-episode');
      episode.type = 'button';
      const posterUrl = safeImageUrl(item.thumbnail);
      if (posterUrl) {
        const poster = makeElement('img', 'detail-episode-poster');
        poster.src = posterUrl;
        poster.alt = '';
        poster.loading = 'lazy';
        episode.append(poster);
      }
      const info = makeElement('span', 'detail-episode-copy');
      info.append(
        makeElement('strong', '', `${item.episode ? `Folge ${item.episode} · ` : ''}${item.title}`),
        makeElement('small', '', item.description || 'Keine Folgenbeschreibung vorhanden.'),
        makeElement('span', 'episode-action-label', 'Details ansehen →'),
      );
      episode.append(info);
      episode.addEventListener('click', () => openMediaDetail(item));
      episodeList.append(episode);
    });
    section.append(episodeList);
    page.append(section);
  }
  detailContent.replaceChildren(page);
}

function routeFromHash() {
  const match = window.location.hash.match(/^#(video|series)\/(.+)$/);
  if (!match) {
    detailPage.hidden = true;
    const hasSearch = Boolean(document.getElementById('media-search')?.value.trim());
    mediaHome.hidden = hasSearch || !currentItems.length;
    mediaLibrary.hidden = !hasSearch;
    renderedDetailSignature = '';
    return;
  }
  let value;
  try {
    value = decodeURIComponent(match[2]);
  } catch {
    mediaHome.hidden = true;
    mediaLibrary.hidden = true;
    detailPage.hidden = false;
    detailContent.replaceChildren(makeElement('p', 'empty-state', 'Der angeforderte Titel ist ungültig.'));
    return;
  }
  renderDetail(match[1], value);
}

function renderMediaHome(items, query) {
  const home = mediaHome;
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
  playButton.addEventListener('click', () => openMediaDetail(newest));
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
        image.loading = 'lazy';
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

  addRow('Neu hinzugefügt', items.slice(0, 5), `${Math.min(items.length, 5)} Titel`, openMediaDetail);
  const episodes = items.filter((item) => item.series);
  const seriesNames = [...new Set(episodes.map((item) => item.series))];
  addRow('Serien', seriesNames.map((name) => {
    const showEpisodes = episodes.filter((item) => item.series === name);
    return {...showEpisodes[0], title: name, series: '', episode_count: showEpisodes.length};
  }), `${seriesNames.length} Serien`, (item) => openSeriesDetail(item.title));
  const films = items.filter((item) => !item.series);
  addRow('Filme', films.slice(0, 10), `${films.length} Filme`, openMediaDetail);
}

function renderMedia(items) {
  currentItems = items;
  const query = document.getElementById('media-search')?.value.toLowerCase().trim() || '';
  const visibleItems = items.filter((item) =>
    `${item.title || ''} ${item.name || ''} ${item.series || ''} ${item.season || ''} ${item.episode || ''}`
      .toLowerCase().includes(query)
  );
  const signature = `${query}|${JSON.stringify(items)}`;
  if (signature === renderedMediaSignature) {
    routeFromHash();
    return;
  }
  renderedMediaSignature = signature;
  renderMediaHome(items, query);
  mediaLibrary.hidden = !query;
  document.getElementById('media-heading').textContent =
    query ? 'Suchergebnisse' : 'Filme und Serien';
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
    routeFromHash();
    return;
  }

  const groups = new Map();
  for (const item of visibleItems) {
    let card = mediaCards.get(item.name);
    if (!card) {
      const element = makeElement('article', 'media-card');
      const openButton = makeElement('button', 'media-open-button');
      openButton.type = 'button';
      const poster = makeElement('span', 'media-poster');
      const image = makeElement('img', 'media-poster-image');
      image.alt = '';
      image.loading = 'lazy';
      const fallback = makeElement('span', 'poster-fallback', '▶');
      poster.append(image, fallback);
      const copy = makeElement('span', 'media-card-copy');
      const title = makeElement('strong', 'media-title');
      const details = makeElement('small', 'media-details');
      copy.append(title, details);
      openButton.append(poster, copy);
      card = {element, openButton, poster, image, fallback, title, details, item};
      openButton.addEventListener('click', () => openMediaDetail(card.item));
      const actions = makeElement('div', 'media-actions');
      const link = makeElement('a', 'download-link', 'MP4 herunterladen');
      link.href = `${apiUrl(`media/${encodeURIComponent(item.name)}`)}?download=1`;
      link.download = item.name;
      actions.append(link);
      element.append(openButton, actions);
      mediaCards.set(item.name, card);
    }
    card.item = item;
    const cloudStatus = item.icloud_synced
      ? (item.local_available ? ' · Lokal und in iCloud Drive' : ' · Nur in iCloud Drive')
      : ' · Nur lokal';
    card.title.textContent = item.title;
    const episodeLabel = item.series
      ? `${item.series}${item.season ? ` · Staffel ${item.season}` : ''}${item.episode ? ` · Folge ${item.episode}` : ''}`
      : 'Film';
    card.details.textContent =
      `${episodeLabel} · ${formatBytes(item.size)} · ${formatDate(item.updated_at)}${cloudStatus}`;
    card.image.hidden = !safeImageUrl(item.thumbnail);
    if (!card.image.hidden) card.image.src = safeImageUrl(item.thumbnail);
    card.fallback.hidden = !card.image.hidden;
    card.openButton.setAttribute('aria-label', `Details zu ${item.title || item.name} öffnen`);
    card.element.querySelector('.download-link').classList.toggle('muted-link', !item.local_available);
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
  routeFromHash();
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

document.getElementById('detail-back').addEventListener('click', () => {
  window.location.hash = '';
});
window.addEventListener('hashchange', routeFromHash);
refresh();
window.setInterval(refresh, 15000);
document.getElementById('media-search')?.addEventListener('input', () => {
  if (window.location.hash) window.location.hash = '';
  if (currentItems.length) renderMedia(currentItems);
  else refresh();
});
