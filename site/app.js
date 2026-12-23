const REPO = "Aryan-coder2008/omniconvert";
const API = `https://api.github.com/repos/${REPO}`;

function formatSize(bytes) {
  if (!bytes) return "";
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

function asset(release, name) {
  return (release.assets || []).find((item) => item.name === name);
}

function setDownload(id, metaId, release, name, fallbackLabel) {
  const link = document.getElementById(id);
  const meta = document.getElementById(metaId);
  const file = asset(release, name);
  if (!file) {
    meta.textContent = `${fallbackLabel} is not in this release yet`;
    return;
  }
  link.href = file.browser_download_url;
  meta.textContent = `${fallbackLabel} · ${formatSize(file.size)}`;
}

function renderVersions(releases) {
  const root = document.getElementById("version-list");
  const published = releases.filter((item) => !item.draft && !item.prerelease);
  if (!published.length) {
    root.innerHTML = '<p class="muted">No published releases yet.</p>';
    return;
  }
  root.innerHTML = published.map((release) => {
    const exe = asset(release, "OmniConvert.exe");
    const apk = asset(release, "OmniConvert.apk");
    const links = [
      exe ? `<a href="${exe.browser_download_url}">EXE</a>` : "",
      apk ? `<a href="${apk.browser_download_url}">APK</a>` : "",
      `<a href="${release.html_url}">Notes</a>`,
    ].filter(Boolean).join(" · ");
    return `<article class="version-item"><div><strong>${release.tag_name}</strong><div class="muted">${release.name || "OmniConvert"}</div></div><div>${links}</div></article>`;
  }).join("");
}

async function loadReleases() {
  const version = document.getElementById("current-version");
  const notes = document.getElementById("release-notes");
  try {
    const [latestRes, listRes] = await Promise.all([
      fetch(`${API}/releases/latest`),
      fetch(`${API}/releases?per_page=20`),
    ]);
    if (!latestRes.ok || !listRes.ok) throw new Error("GitHub release lookup failed");
    const latest = await latestRes.json();
    const releases = await listRes.json();
    version.textContent = `Latest version ${latest.tag_name}`;
    notes.textContent = latest.body || "No release notes were published for this version.";
    setDownload("download-exe", "exe-meta", latest, "OmniConvert.exe", "Windows x64");
    setDownload("download-apk", "apk-meta", latest, "OmniConvert.apk", "Android 7.0 and later");
    renderVersions(releases);
  } catch (error) {
    version.textContent = "Latest version unavailable";
    notes.textContent = "Open GitHub Releases if the download buttons do not start automatically.";
    document.getElementById("version-list").innerHTML = '<p class="muted">Could not load the release list.</p>';
  }
}

loadReleases();
