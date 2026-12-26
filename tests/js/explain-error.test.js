const assert = require("assert");
const fs = require("fs");
const path = require("path");
const ErrorHelp = require("../../static/explain-error.js");

global.UI = { escape: s => String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;").replace(/"/g, "&quot;") };

const REASONS = {
  "Download disk is full: All candidate downloads failed (tried 1 candidates)": "The download disk is full",
  "YouTube blocked this IP: All candidate downloads failed (tried 2 candidates)": "YouTube is blocking this server",
  "All candidate downloads failed (tried 5 candidates): HTTP 403 Forbidden - try providing/refreshing YouTube cookies": "YouTube refused the download",
  "All candidate downloads failed (tried 3 candidates): Age-restricted video: upload a cookies.txt": "This video is age-restricted",
  "AcoustID verification failed: no candidate matched expected recording x (tried 6 candidates)": "No video had the right recording",
  "No suitable YouTube match found (filtered by duration/forbidden words)": "Not found on YouTube",
  "No candidate met min_match_score=0.80 (AcoustID disabled; tried 4 candidates)": "No video looked similar enough",
  "Audio postprocessing failed (local ffmpeg error): x": "The app cannot convert audio on this machine",
  "Audio conversion failed for this video (x).": "This video's audio could not be converted",
  "All 12 track(s) failed to download": "No track could be downloaded",
  "Error fetching album from Lidarr: Cannot connect to Lidarr at http://lidarr:8686": "Lidarr is not answering",
  "Lidarr authentication failed (401). Check LIDARR_API_KEY.": "Lidarr refused the API key",
  "DOWNLOAD_PATH '/downloads' is not mounted: x": "The download folder is not available",
  "Stopped: no download progress for 30 minutes": "The album got stuck and was stopped",
  "Internal error: x": "Something went wrong inside the app",
};

for (const [reason, title] of Object.entries(REASONS)) {
  assert.strictEqual(ErrorHelp.title(reason), title, reason);
}

assert.strictEqual(ErrorHelp.describe("2 track(s) failed to download out of 10"), null);
assert.strictEqual(ErrorHelp.title("Lidarr rejected the request: name taken"), "Lidarr rejected the request: name taken");
assert.strictEqual(ErrorHelp.title(""), "Failed");
assert.strictEqual(ErrorHelp.title(null), "Failed");

const hostile = "<img src=x onerror=alert(1)>";
assert.ok(!ErrorHelp.html(hostile).includes("<img"));
assert.ok(!ErrorHelp.html("Internal error: " + hostile).includes("<img"));

const settings = fs.readFileSync(path.join(__dirname, "../../templates/settings.html"), "utf8");
for (const reason of Object.keys(REASONS)) {
  const { link } = ErrorHelp.describe(reason);
  if (link) assert.ok(settings.includes(`id="${link.href.split("#")[1]}"`), link.href);
}
