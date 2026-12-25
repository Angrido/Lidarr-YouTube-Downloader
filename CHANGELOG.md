# Changelog

## 2.0.3

### Security
- **Login is now required** (GHSA-4xr7-9rvf-hcwc). Until a username and
  password exist, every page opens a *Create your login* screen and the API
  answers 401, so nobody on the network can read or change the settings or
  download the database. Lidarr's Newznab / SABnzbd bridge and
  `/api/health` keep working. Existing installs see the screen once; set
  `AUTH_REQUIRED=false` only behind a reverse proxy that already
  authenticates, and the app then warns at startup.
- The session cookie no longer carries a plain hash of `AUTH_PASSWORD`
  (it is now keyed with the session secret): everyone signs in once again.
- The thumbnail proxy serves only raster images (no SVG), sandboxed.
- URLs such as `https://127.0.0.1\@i.ytimg.com/` passed the YouTube and
  thumbnail host checks while the request went to `127.0.0.1` (the URL
  parsers disagree on `\`): every host allow-list now refuses backslashes,
  spaces and `user@` in the address. The thumbnail proxy also stops at 8 MB,
  and a playlist import no longer sends a request to a cover URL outside the
  allowed image hosts (it used to probe it for the notification).
- A wrong username no longer answers faster than a wrong password, so the
  login does not tell whether a username exists. Responses carry
  `X-Content-Type-Options: nosniff` and `Referrer-Policy: same-origin`.
- Lidarr deleting a download-client job with *delete files* can no longer
  remove the whole download folder when the job pointed at it.
- **A damaged `config.json` no longer opens the app**: when the file could
  not be read the login fell back to "not set up yet", so whoever reached
  the page first could create the account. The app now stays closed and says
  which file to fix; the file is left untouched.
- A playlist cover is fetched with the same checks as the thumbnail proxy
  (allowed hosts on every redirect, image types only, 8 MB).
- The sign-in rate limit is safe under parallel requests, and its memory no
  longer grows with every new address.
- Lidarr can no longer grab an album marked *Never download* through the
  download client.
- **Changing the login asks for the current password**: a browser left
  signed in, or whoever holds the API key, can no longer replace the
  username or password or turn the login off. Wrong attempts count toward
  the sign-in limit.
- An album or artist name containing `$NAME` or `%(field)s` was expanded by
  yt-dlp when the file was written, which could put the value of an
  environment variable in a folder name. Names are now used as they are.
- A plain Discord message can no longer ping `@everyone` through a name
  taken from YouTube, and is shortened to Discord's 2000 characters
  instead of being refused.

### Added
- **Account menu**: once signed in, the sidebar (and the avatar in the phone
  top bar) shows who is signed in, with *Sign out* and a shortcut to
  Settings › Security, so logging out no longer means digging through
  Settings.
- **Choose where manual downloads go**: Settings › Library & metadata ›
  *Save manual downloads to library* (on by default, or
  `MANUAL_TO_LIBRARY=false`). Off keeps a track fetched by hand in the
  download folder.
- **Errors say what happened and what to do**: a failed download now shows a
  plain title (*YouTube is blocking this server*, *The download disk is
  full*, *Not found on YouTube*...), the way out and, when there is one,
  a link to the right setting. The original message is under *Technical
  details*. Used in Logs, Downloads and the failed-tracks dialog.
- **Logs › Problems**: every failure in one list. A failed track has a
  *Choose video* link that opens the picker for its album.
- **Library warnings**: when Lidarr does not answer or ffmpeg does not work,
  a banner at the top says why and offers the next step, instead of
  downloads failing one by one.
- A banner on every page when the app itself stops answering; it goes away
  when the app is back.

### Changed
- **Settings show one section at a time**, with the less common options
  behind *Show advanced settings*. An advanced option you changed stays
  visible, and search still finds all of them. Descriptions are shorter,
  and each notification channel is folded with an On / Off badge.
- **Simpler Library header**: *Sync* and *Download all*. *Explore* is in the
  navigation, and the connection test is now the Lidarr tile, which also
  runs by itself when the page opens.
- Clearer names in Logs (*Album failed*, *Album incomplete*, *Failed
  tracks*) and Settings (*Check automatically*, *Download what is found*).

### Fixed
- **Manual downloads reach the library**: a track fetched by hand stayed in
  the download folder when a library folder is set; it is now moved there
  like an album run does, unless the new setting is off.
- **An interrupted copy to the library is picked up again**: albums left in
  the download folder by a full or unreachable library were never copied.
  The next run copies them without downloading again, a file is never left
  half written, and the failure shows in Logs as *Import failed*.
- **Full disk**: with `/config` on the full disk a failed track was not
  recorded and the queue did not pause.
- An album whose tracks were all skipped no longer counts as downloaded.
- Telegram sends the text when it refuses the cover (the notification used
  to be lost); Discord shows the cover of playlist imports again.
- Lidarr's search through the bridge matches accented and non-Latin names
  exactly (an artist in another script used to match any search).
- Explore's artist chart shows the right rank when an entry is unusable.
- Covers are found for names with quotes, and PNG covers are tagged as PNG.
- An invalid AcoustID key is reported as such instead of "no match".
- The queue no longer jumps back to the old order for a few seconds after a
  drag.
- Malformed requests (out-of-range numbers, broken Unicode, a list where
  text belongs) answer 400 instead of 500.
- A playlist import without an album title keeps the playlist's name in the
  history, a stopped import no longer sends a *Failed* alert, and the
  summary no longer counts failed tracks as saved.
- **Phone in landscape and short windows**: Settings, the account menu and
  the theme toggle were outside the window with no way to scroll to them.
- A dialog reopened right after closing it vanished and left the page
  unscrollable.
- *Now downloading* stayed on the last album while the queue was paused or
  outside its hours; the pause button now follows a pause made on another
  device.
- Two tracks with the same title on one album were shown as one row in the
  Downloads history.
- Screen readers and voice control read the brand, account and play buttons
  with the text on screen; the login error points at the field to fix.
- A queue moving only a few tracks a day showed "0.0 tracks/min" beside a
  days-long estimate; the pace now reads in tracks/h or tracks/day.
- The Library card showed yt-dlp's raw speed ("3.18MiB/s", or "N/A"); it
  now matches the Downloads page.
- On touch screens the settings search and section pills, accent swatches,
  queue move buttons, checkboxes, switches, the filter chips on Library,
  Downloads and Logs, the word and event chips in Settings and Explore's numbered play
  buttons reach the 44 px touch target.
- Reordering the queue with a malformed body answered HTTP 500; renaming
  the login without a new password skipped the username length limit.
- **Never download really means never**: excluding an album now also drops
  its waiting Lidarr grab (it used to stay *Queued* and come back after a
  restart), is refused while the album runs as a Lidarr grab, and the
  download buttons and `POST /api/download/…` refuse an excluded album
  (409). The sync status count leaves excluded albums out.
- **Stop keeps Lidarr's grabs running**: the Stop button stopped every
  Lidarr grab downloading in parallel too, and each one vanished from
  Lidarr's queue. It now stops only the album shown.
- **Stuck-album watchdog**: copying a finished album to a slow library
  share no longer counts as "no progress" (it restarted the app in the
  middle of the copy), and a Lidarr grab the watchdog stops is reported to
  Lidarr as failed, so Lidarr searches again, instead of disappearing.
- **Daily backup on a full disk**: a failed backup retried every 10
  seconds and left a partial copy each time; it now cleans up and waits an
  hour. An invalid `auto_backup_keep`, `daily_summary_hour` or
  `stall_timeout_minutes` in config.json falls back to the default.
- **Stop and Skip work on manual downloads and playlist imports**: a manual
  download ignored them, and an import went on to the end of the running
  video. A manual download that waited more than 5 minutes for its turn was
  dropped without a word; it now shows in Logs.
- **Playlist imports**: a video without a title stopped the whole import;
  *[Private video]* and *[Deleted video]* entries are left out, also by the
  watched playlists, which no longer download again a video already
  imported from a YouTube Music link.
- `POST /api/download/stop` clears the queue without leaving the waiting
  Lidarr grabs *Queued* in Lidarr.
- A track downloaded again by hand got the number and tags of the first
  track with the same title on the album (two *Interlude*s, for example).
- The preview player kept retrying a refused YouTube address for 5 minutes,
  for example after the VPN changed its IP.
- An out-of-range `DAILY_SUMMARY_HOUR`, `AUTO_BACKUP_KEEP` or
  `STALL_TIMEOUT_MINUTES` environment variable falls back to the default
  also before the first save in Settings.
- Saving the login in Settings showed *Could not read the login status*
  although it had worked.
- **Login**: a username or API key with accented letters (e.g. `lucà`)
  gave an error 500 and the account could never sign in; a `next=/\host`
  link after login could send the browser to another site.
- The Library said *Your library is complete* before the first sync, and
  *Synced* also when the sync had failed.
- Lidarr connection errors showed Python exception text; they now say
  whether the address, the port or the API key is wrong, and never show a
  user name or password contained in the address.
- The setup page scrolled sideways on phones.

## 2.0.2

### Added
- **Stuck albums no longer stop the queue** (issue #129). An album that
  makes no progress for `stall_timeout_minutes` (Settings › Automation ›
  *Stop a stuck album after*, 30 min by default, 0 turns it off) is stopped,
  logged as an album error and notified, with every thread's stack in the
  console log. If it is still stuck 5 minutes later (a thread blocked
  inside a network read or ffmpeg cannot be interrupted) the album leaves
  the queue and the app restarts itself, so the next album starts instead of
  the queue waiting for a manual restart.
- **Download hours** (Settings › Automation): queued albums only start
  between two times you choose (server time, past midnight allowed, e.g.
  23:00–06:00); an album already downloading finishes. The queue's
  time-left line says it is waiting for the download hours. Empty = any
  time (default).
- **Speed limit per track** (Settings › YouTube access › Request pacing,
  `yt_rate_limit_kbs`): caps each track's download speed in KB/s so the
  rest of the network keeps its bandwidth. 0 = no limit (default).
- **Never download an album** — the track list of an album in the Library
  has *Never download*: the album leaves the Library, the queue, the
  scheduler and the Newznab feed Lidarr searches, while staying monitored
  in Lidarr. A toast offers *Undo*, and Settings › Library & metadata ›
  *Never download* lists the excluded albums with *Allow again*. Schema 14
  adds the `excluded_albums` table.
- **Daily automatic backups** (Settings › Backup & restore,
  `auto_backup_keep`): once a day the database is copied to
  `/config/backups`, keeping the newest N copies. 0 = off (default).
- **Daily summary notification** — tick *Daily summary* on any channel
  (Telegram, Discord, Ntfy, Apprise) to get, once a day at
  `daily_summary_hour` (9 by default), the tracks downloaded and failed in
  the last 24 hours and the albums waiting in the queue.
- `GET /api/debug/threads` (behind the login, when enabled) shows the
  stack of every thread and any album the watchdog is watching, to attach
  to a bug report.
- **No more downloading the same track twice** (issue #112). 7 % of the successes in a
  real database (4 112 of 58 344, ≈ 41 GB) were a recording the app already
  had: box releases that list the album on every medium (*Appetite for
  Destruction*: 280 tracks, 62 recordings), the same song on the single,
  the album and a compilation, an album queued again once its download
  folder had been cleaned up. Tracks are now identified by their
  MusicBrainz recording id (schema 13 adds `recording_id`, `video_id`,
  `file_path`, `file_size`, `reused_from` to the history and backfills the
  existing rows in about a second). `dedupe_mode` (Settings › Duplicate
  tracks) is `log` by default: it only logs what it would have done
  (`Dedupe (log only): …`). With `reuse` a recording that repeats inside a
  release is downloaded once (`dedupe_same_album`: `skip` the other
  positions, or `copy` the file to each), and a recording that already has a
  fingerprint-verified file in the library is copied and re-tagged for the
  new album instead of searched and downloaded (another edition of the
  same album always; singles and compilations with `dedupe_cross_album`). Never
  reused: files whose audio was not identified as that recording, anything
  from the download folder when a library path is set, `[silence]` /
  `[data track]`, and anything on a forced re-download. A Lidarr grab
  always gets a file for every position. The app's own downloads and
  Lidarr's grabs of the same album no longer fight: a grab for an album the
  app has already copied to the library finishes on that folder (instead of
  failing with *No files available to import* and getting the release
  blocklisted), and albums the app has just copied are kept out of the
  indexer feed for the retry window. Both only in `reuse`; `log` records what
  it would have done.
- **VPN with gluetun** (Settings → YouTube access → VPN, or `VPN_PROXY_URL`
  / `GLUETUN_CONTROL_URL` / `GLUETUN_API_KEY`): every request to YouTube
  goes through gluetun's HTTP proxy, and the app can restart the VPN for a
  new IP — with **Change IP now**, every N albums, or after YouTube blocked
  a request (*Sign in to confirm you're not a bot*, *Too many requests*).
  The IP only changes while nothing is downloading: the queue lets the
  running albums finish, changes the IP, then carries on (a manual retry
  of a failed track counts as a running download, so it is never cut off).
  A track that fails while YouTube is blocking is not held against it: it
  does not count toward its retry backoff, and the rest of that album waits
  for the new IP instead of failing the same way: the album goes back to the
  head of the queue and carries on as soon as the IP has changed. A track
  stops trying as soon as every player client was refused (*not a bot*,
  *Too many requests*, *rate-limited by YouTube*) instead of spending
  minutes on attempts the same IP would refuse, so the change of IP is not
  held back by it. While a block waits for its rotation the queue starts
  no new album (it would only fail on the refused address and be lost to the
  retry window), the wait after a block is 60 s instead of 5 minutes, and a
  restart that came back on the same IP does not count as an answer. The
  bgutil PO-token provider uses the same proxy. See
  `docker-compose.gluetun.yml`.
- **Spotify, Deezer, Apple Music and ListenBrainz links** on the Import
  page: paste a playlist or album and every track is searched on YouTube
  (same scoring as Lidarr albums), tagged with its own artist and saved
  with an `.m3u8` playlist file. **Add albums to Lidarr** looks up the
  albums of the selected tracks on MusicBrainz, adds them and queues them
  instead. Spotify works without a key (first 100 tracks of a playlist);
  a Spotify app's client ID and secret in Settings reads every track.
- **Optional login** (Settings → Security, or `AUTH_USERNAME` /
  `AUTH_PASSWORD`): every page and API asks for a sign-in, with an API key
  (`X-Api-Key` header or `?apikey=`) for scripts. Lidarr's Newznab /
  SABnzbd calls and `/api/health` keep working without it. Off by default.
- **Lidarr tag for downloaded artists** (issue #89): set a tag such as
  `youtube` in Settings → Library & metadata and every artist this app
  downloads for is tagged with it in Lidarr. Lidarr tags artists only, not
  albums or tracks.
- **Apprise notifications**: one URL per line for any of the 100+
  services Apprise supports (Gotify, Pushover, Matrix, email, webhooks…),
  with the same event filters and a test button.
- **For you** in Explore: artists similar to the ones in your Lidarr
  library, from YouTube Music's related artists, refreshed every 6 hours.
- **Host allow-list** (`ALLOWED_HOSTS`, optional) — comma-separated host
  names or addresses the app answers to; any other `Host` header gets a
  400. It stops a web page that points its own name at your server
  (DNS rebinding) from being treated as same-origin. Off by default;
  `localhost` is always allowed and `*.example.com` matches sub-domains.
- **Time left on the queue** (issue #113). Downloads shows, above the queue, how long
  the queue will take (*About 21–40 days left · 9,585 albums · ~139,000
  tracks · 3.3 tracks/min (24 h) · most likely 29 days, around 23 Nov*) and
  the Library's Queue tile carries the same estimate. The tracks waiting
  are the missing tracks of the queued albums as Lidarr counts them (an
  album not in the cache counts as the average); the pace is measured from
  the download history by the clock, so pauses, VPN restarts and failed
  attempts are inside it; the answer is a range from the slower and
  quicker quarters of the last 24 hours and the 7-day pace, with the
  24 h pace in the middle. It says so when the queue is paused, held for a
  VPN rotation or a pending restart, when there is too little history, when
  the last hour is far under the day's pace or most tracks are failing, and
  an *i* button explains the calculation. `GET /api/queue/eta` (cached
  15 s); `/api/stats` is unchanged.
- **Partially downloaded albums** (issue #126). Lidarr's Wanted list leaves
  out a monitored album as soon as one of its tracks has a file, so an
  album with 3 of 12 tracks never reached the Library, the scheduler or
  Lidarr's searches through the download client. With *Include partially
  downloaded albums* (Settings › Automation, `sync_partial_albums`, off by
  default) each Lidarr sync also reads Lidarr's album list and adds every
  monitored, released album of a monitored artist that has some but not
  all of its tracks. Only the missing tracks are downloaded. Turning it on
  or off starts a sync right away.

### Changed
- **Stop stops the album, not the queue** — the *Stop* button on the
  Library and Downloads pages used to stop the download **and** empty the
  whole queue. It now stops only the album downloading; the next queued
  album starts (pause the queue to stop everything, *Clear queue* still
  empties it). `POST /api/download/stop` keeps clearing the queue unless it
  is sent `{"clear_queue": false}`.
- **Phones: content first** — on the Library the four status tiles are one
  swipeable row and the actions a 2 × 2 grid, so the albums start much
  higher; on Downloads the *Now downloading* card puts a small cover beside
  the title instead of a large one above it, so the track list shows
  without scrolling. The tab bar is more opaque, so page text no longer
  shows through its labels.
- **Lighter queue dispatcher** — while an album is downloading and Lidarr
  has no grab waiting, the dispatcher no longer reads the whole queue every
  2 seconds (8 600 rows on a large install, for nothing); when it does read
  it, only the queued rows' id and *force* flag are loaded.
- **Smoother motion** — moving between pages cross-fades the content while
  the sidebar and tab bar stay still, cards and shelves rise in gently as
  you scroll, and Explore shelves, album tracklists and the Insights tiles
  come in one after another. All of it is off with *reduce motion*.
- **The YouTube page is now Import** (`/import`; old `/youtube` links
  redirect), since it takes Spotify, Deezer, Apple Music and ListenBrainz
  links too. Pasting a link fetches it straight away, the link stays in the
  address bar so a reload or a shared `?url=` opens the same tracks, and a
  finished import stays on screen with *Import another link* instead of
  disappearing after four seconds. Long playlists scroll faster.
- **Same typeface everywhere**: the UI ships Inter (variable, self-hosted,
  no network needed) instead of whatever the OS has, so Windows, Linux and
  Android look like macOS did. Every page header now has its small label
  (Activity, Analytics, Configuration), and on phones the Library's
  Explore / Check / Sync buttons fit on one row.

### Fixed
- **Restart loop after a yt-dlp release** (issue #132) — the startup
  update check compared version strings, so `2026.12.06` (installed) and
  `2026.12.6` (PyPI) looked different: every boot reinstalled the same
  version and restarted. Versions are now compared numerically, at startup
  and on Settings › *Update yt-dlp*, and an older PyPI version is never
  installed.
- **The queue no longer stops until a restart when the VPN keeps its IP**
  (issue #129): after YouTube blocked a request the queue waited for a new
  IP, and a VPN that came back on the same address kept it waiting
  forever. Three such restarts in a row now count as a failed rotation and
  the queue carries on; while it waits, Downloads and the Library say
  *VPN restarting* instead of looking stuck. A failed restart after the
  yt-dlp update no longer leaves the queue held either.
- **Thumbnail proxy serves images only**: `/api/thumbnail` could be made to
  serve a web page from a Google host on the app's own address, and to
  follow a redirect anywhere.
- **Changing the login password signs out every other session** (they
  stayed valid for 30 days). Everyone signs in again once after updating.
- The Queue tile no longer reads "≈ at least 3 days left".
- **Scheduler runs and Lidarr indexer searches no longer scan the download
  history**: the two "albums done recently" lookups are pinned to the
  timestamp index (they scanned a whole index, ≈ 100 ms on 60 000 rows), the same fix as
  `/api/stats` below.
- **The Lidarr album cache no longer grows forever**: expired entries are
  dropped once it holds 500 albums.
- **Less database work on busy pages and syncs**: the History page counts
  each outcome in one pass instead of three; removing an album renumbers the
  queue in one statement instead of one update per row; a sync queues all its
  new albums in one transaction; the live queue stream rebuilds the queue
  only when its rows change (or every 10 s); Lidarr indexer searches reuse
  the album index until a sync finishes.
- **`/api/stats` no longer scans a whole index on every poll**: the "albums
  downloaded today" count made SQLite walk the entire `(album_id, success)`
  index (1 s on a laptop, 5 to 6 s on a busy NAS with 110k tracks) for a number
  that is almost always tiny, and the pages poll that endpoint. The query is now
  pinned to the timestamp index and answers in under a millisecond.
- **Track total in the tags**: files taken from a Lidarr album were tagged
  with a total of 0 (`TRCK` `1/0`, `trkn` `(1, 0)`, `tracknumber` `1/0`)
  because Lidarr's album has no `trackCount` of its own. The total is now
  the number of tracks on that disc (falling back to the release's count),
  for MP3, M4A and Opus; a copy made by the duplicate-track reuse gets it
  too.
- **A song by another artist could win the per-track search** (issue #118).
  YouTube Music's flat search results often carry neither a duration nor the
  credited artist, so a same-title song by someone else scored on its title
  alone (neutral duration, the generic YT Music bonus) and could reach the
  "good enough" score that ends the search: *Catch a Stray*, 2:57, beat the
  real 4:42 *CATCH A STRAY*. A candidate whose duration is unknown while the
  expected one is known is now provisional: it cannot end the search, the
  strongest few (3 per search, 8 per track) have their own metadata read,
  and they are scored again, so the duration window and the artist check can
  reject them. A lookup that fails leaves the candidate in the pool as before.
- **Fewer vulnerabilities in the image**: the container drops to `PUID` /
  `PGID` with `setpriv` (util-linux, already in the base image) instead of
  `gosu`. Debian's `gosu` is a Go binary built with Go 1.24.4, which image
  scanners flag with dozens of Go standard-library CVEs; nothing in the
  image is written in Go any more.
- **No pip in the image**: the urllib3 2.7.0, msgpack 1.1.2 and setuptools
  70.3.0 that scanners reported were pip's own bundled copies (the app's
  urllib3 is current). pip is removed once the image is built, and yt-dlp
  updates without it: at startup and from Settings the app downloads the
  latest yt-dlp wheel (and the yt-dlp-ejs version it pins) from PyPI,
  checks its SHA-256 and unpacks it into `/config/ytdlp`, which is used
  from the next start on. That also works when the container runs as
  `PUID`, where pip could not write to the system packages. A newer image
  makes the saved copy obsolete and it is deleted.
- Logs on phones: the dismiss button no longer takes a row of its own; it
  sits in the corner of the entry.
- The tab bar's "downloading" dot no longer covers the Downloads icon.
- A YouTube playlist imported with only its name (the album field left
  empty, the default for playlists mixing several channels) was saved in
  an extra `untitled` subfolder and showed as *Unknown Album* while
  downloading. It now lands in `<download path>/<playlist name>/` and the
  now-downloading card shows the playlist name.
- **Complete albums leave the Library** — an album Lidarr already has in
  full (every track *In library*) could stay in the missing list and be
  queued again until the next sync noticed. When its queue run finds
  nothing to download because every track is in Lidarr, it is now removed
  from the list straight away.
- **Track deletion stays inside your folders** — deleting a track from the
  history only removes files under the configured download and library
  folders (symlinks resolved), and `audio_format` is limited to the formats
  the app can write (`mp3`, `m4a`, `opus`, `flac`, `aac`, `ogg`); a stored
  value outside that list falls back to `mp3`.

## 2.0.1

### Added
- **Request pacing** (Settings → YouTube access, issue #98): the pause
  between yt-dlp's requests and a random pause before each download (min /
  max, 1–5 s by default) can now be set from the page, to avoid YouTube
  blocks at the cost of slower albums.

### Changed
- **Readable buttons with any accent** — white text on the accent
  (primary buttons, the queue badge, the gradient) was below WCAG AA
  (4.35:1 on the default violet, under 3:1 on the green and orange
  presets). Accent fills behind white text are now a little deeper, so
  every preset passes 4.5:1; light accents keep their colour with dark
  text.
- **Bigger touch targets** — on phones and touch screens buttons, icon
  buttons and fields are at least 44 px, and chips and segmented controls
  get a 44 px tap area.
- Small labels (eyebrows, badges, *Instant*) are 12 px instead of 11 px.

### Fixed
- A negative pause value made the download fail; pauses are now at least
  0 s and the maximum is never below the minimum.
- **Lyrics and ReplayGain on every download** — *Save lyrics* and *Apply
  ReplayGain* only worked for Lidarr albums. Retried failed tracks,
  manual downloads and YouTube / Explore imports now get them too, and
  their audio quality shows up in the download history.

## 2.0.0

### Added
- **Explore** (`/explore`): a music catalog inside the app.
  - Home with new releases, top songs per country (picker), trending
    tracks, new albums, top artists, chart playlists, new music videos and
    moods & genres, as horizontal shelves.
  - Artist pages (popular songs, albums, singles & EPs, videos, similar
    artists, *Add artist*), album pages (big cover, tracklist with
    durations) and playlist pages (track selection, bulk import). Deep
    links work: `/explore?album=<browseId>`, `?artist=`, `?playlist=`,
    `?q=`.
  - Every album is matched to a MusicBrainz release group through Lidarr
    (title, artist, year, track count; remasters, deluxe editions,
    compilations and "Various Artists" handled) and shows its state:
    complete, tracks missing, not monitored, not in Lidarr, not on
    MusicBrainz, or several matches to pick from. The main button follows
    it: *Add & download*, *Download missing*, *Monitor & download*,
    *Complete*, *Import from YouTube*.
  - *Add & download* adds the album to Lidarr, queues it, and remembers the
    YouTube Music album it came from: the download uses that album's
    tracks directly instead of searching for it again.
  - Releases that are not on MusicBrainz, and playlists, are imported
    through the existing YouTube import (tags and cover included).
  - **Artists that are not on MusicBrainz** (Lidarr cannot track them) get
    *Add from YouTube*: one click creates `<music library>/<Artist>/` with
    one `<Release (Year)>` folder per album or single, the way Lidarr lays
    out a library, and downloads them in turn with tags, embedded covers,
    `cover.jpg` and `artist.jpg`. Artists that YouTube Music lists only
    videos for get each song as a single, with "Artist - Title (Official
    Video)" noise removed and guests kept as "(feat. …)". Releases already
    imported are skipped, so clicking again later only fetches new ones.
    Progress, *Stop after this release* and an "Imported from YouTube"
    badge show on the artist page; an *Add to MusicBrainz* link is offered
    too. Albums imported from Explore use the same `Artist/Album (Year)`
    layout.
  - YouTube imports now embed the cover in every file and write the
    release year.
  - Preview any track in a persistent mini player (play/pause, previous /
    next, seek, volume).
  - Search with suggestions (press `/`).
  - When YouTube Music does not answer, Explore says so and offers
    *Retry*; the rest of the app is unaffected. Results are cached (feeds
    30 min, pages 24 h).
- Settings keys `explore_country` (default `IT`) and `explore_language`
  (default `en`); env `EXPLORE_COUNTRY` / `EXPLORE_LANGUAGE`.
- Explore adds artists and albums to Lidarr through Lidarr's own API
  (root folder, quality and metadata profile taken from the root folder
  defaults or the sliders button); Lidarr is never asked to search its own
  indexers for them.
- Albums and tracks downloaded for an artist whose folder has no
  `artist.jpg`/`folder.jpg` get one (Lidarr's artist poster, then Deezer,
  then YouTube Music); an existing image is never replaced.
- Lidarr validation errors (HTTP 400) are now reported in plain words.
- The Library accepts `/?q=` to open with a search.
- **Watched YouTube playlists** (Settings → Library & metadata, issue #96):
  every hour each video of the listed playlists that hasn't been
  downloaded yet is imported as one album — "Artist - Album (1974) [Full
  Album]" becomes `Artist/Album (1974)/`. Made for full-album uploads such
  as vinyl rips.
- **Appearance** (Settings, first section): pick the accent colour (six
  presets or any colour) and the aurora behind every page — from the album
  covers, always your colour, or off. Saved on the server, so every device
  uses it; any colour stays readable (accent text keeps AA contrast and
  button text turns dark on light accents).
- **Pause / resume the download queue** from the Downloads page: while
  paused nothing new starts (manual, scheduler, Lidarr grabs and the
  playlist watch all wait) and the album already downloading finishes.
- The queue **pauses itself when the download disk is full** and sends one
  notification, instead of failing album after album.
- **Run check now** next to the scheduler switch, with the time of the next
  automatic check.
- **Retry schedule per track** in the Library tracks dialog ("Retry in 6
  days", "Gave up after 5 tries"), and a **Stuck tracks** table in Insights
  listing tracks that keep failing and when they are tried again.
- The download history can be searched and filtered on the server, so the
  filters cover all of it rather than the page shown.

### Changed
- **New look ("Aurora").** Dark by default (a theme you already picked is
  kept; "automatic" may need picking once more), a vivid accent with a
  gradient, glass surfaces, and a slow aurora behind every page that takes
  the colours of the album you are looking at, downloading or playing.
  Covers tilt toward the pointer, lists rise in, progress bars shimmer and
  numbers count up — all of it off when the system asks for reduced
  motion. Browsers without the newest CSS colour features get fixed
  fallback colours.
- **History is kept for 90 days** (or the retry wait, if longer): older
  log entries and candidate details, and failures a later success already
  replaced, are deleted after each Lidarr sync. Successful downloads are
  kept, since the playlist watch and artist import rely on them.
- **Multi-disc albums** name their files with the album-wide track number
  (`13 - Intro.mp3`) so disc 1 and disc 2 no longer overwrite each other,
  and their tags carry the disc number. Single-disc albums are unchanged.
- The official YouTube Music album must now really match the Lidarr title:
  a live album or a look-alike ("Nevermind (Live)" for "Nevermind", "Alive
  2007" for "Live") is no longer taken for the studio one; edition
  suffixes (deluxe, anniversary, remaster…) still match. Albums that miss
  fall back to the per-track search.
- A changed scheduler interval applies at once, without a restart.
- **Always the latest versions.** Every image build takes the newest Python
  (`python:3-slim`, now 3.15), Debian packages, Deno and Python libraries;
  `docker compose up -d --build` does it too, and the bgutil sidecar is pulled
  fresh. Wheels a brand-new Python lacks are compiled in a separate build
  stage, and a build that would ship broken (dependency conflict, the app no
  longer importing, ffmpeg/Deno/fpcalc missing) now fails instead. CI tests on
  the newest Python as well and re-checks every Monday. The unused
  `bing-image-downloader` and `gunicorn` dependencies are gone.
- **A completely redesigned interface.** Every page now shares one design
  system (`static/components.css` + `static/app.js`): a sidebar on desktop
  and a tab bar on phones with a live queue badge and a "downloading" dot,
  light and dark themes that follow the system (or a manual choice that is
  remembered), system typography, one indigo accent, layered surfaces,
  frosted navigation, bulk-action bar and dialogs, soft shadows and
  motion that respects *Reduce motion*.
  - **Library** opens with status tiles (Lidarr, ffmpeg, queue, scheduler)
    and a cover-art grid with hover actions, elegant selection and a
    floating bulk-action bar; list and table views remain.
  - **Downloads** shows the active album as a "Now playing" card with
    per-track progress (searching, downloading with speed, checking,
    tagging, done, failed, skipped), a reorderable queue and a history you
    can filter by outcome and audio quality.
  - **Insights** charts were redrawn: readable labels at any width, hover
    tooltips, legends and a table view.
  - **Logs** colour-codes severity, filters by type and retries inline.
  - **YouTube import** has a prominent URL field and a preview of the
    playlist before importing.
  - **Settings** is organised in sections with a jump list, iOS-style
    switches and segmented controls, inline validation, a clear
    saved/unsaved state, an always-visible ffmpeg verdict and a drop zone
    for restoring backups.
  - **Setup** is a step-by-step wizard with a live connection test.
- Icons are a bundled SVG sprite; the Font Awesome CDN is no longer loaded,
  so the UI works fully offline.
- New app icon; the PWA manifest ships PNG and maskable icons and an iOS
  touch icon, and the browser/status bar colour follows the theme.
- `/api/stats` also returns `queued` and `active` (any download, including
  Lidarr download-client jobs).
- Press `/` to jump to the search field on Library and Settings.
- Phone-friendly hit targets: buttons, fields, chips and segmented controls
  grow to 36–42px on touch screens.
- The phone tab bar shows **Explore** instead of YouTube; the YouTube
  import stays in the sidebar and is linked from Explore (*Import a link*).
- Database schema v12: new `album_source_hints` table.
- Log lines of an album run carry the track number (`[02]`), so tracks
  downloading in parallel no longer interleave anonymously, and the few
  album-run lines that lacked the indent now have it.

### Fixed — found in real download logs
- **Age-restricted videos no longer stall an album for minutes.** yt-dlp's
  "Sign in to confirm your age" was retried for every player client ×
  format selector × postprocessor (≈40 attempts, 6+ minutes per track) and
  every attempt was logged as a warning. Without cookies the download now
  stops at the first age gate; with cookies each client is tried once.
  Private, removed, members-only and region-locked videos stop at once.
  The track gets one line explaining what to do (upload a signed-in
  cookies.txt, or re-export it if it is not signed in).
- **An unusable album-playlist track falls back to a normal search.** When
  the official YT Music album entry cannot be downloaded (e.g. it is
  age-restricted) other uploads of the same song are tried instead of
  failing the track.
- **cookies.txt no longer breaks under parallel downloads.** yt-dlp rewrites
  its cookie file at the end of every run without locking, so two tracks
  downloading at once could read a half-written file ("does not look like a
  Netscape format cookies file") and the rewrite could replace a signed-in
  export with a rotated, logged-out jar. Every yt-dlp run now gets a private
  copy; your file is never modified. Files without the Netscape header line
  are accepted (the header is added), JSON exports are rejected on upload
  with a clear message, and an unusable file is ignored with a single
  warning. Settings shows when the configured file is being ignored.
- **Tracks are no longer downloaded twice.** When AcoustID had no data for
  any candidate, the best one was deleted and downloaded again; the first
  download is now kept.
- **Official album tracks without AcoustID data are kept** right away
  instead of going through the unverified fallback.
- **AcoustID results without linked recordings count as "no data", not as a
  mismatch**, so the candidate is no longer banned ("got=None").
- **Generic titles (Intro, Outro, Interlude, Skit, [untitled]…) need the
  artist's channel or name.** Any video containing "intro" used to qualify,
  so an album intro could match a DJ jingle.
- **Bracketed titles such as "[untitled]" match uploads without the
  brackets**, both in the per-track search and in the album playlist.
- **Album-playlist matching by position.** When titles differ but the YT
  Music album has the same number of tracks and the track at the same
  position has the same duration, it is used. Such a match is still checked
  by AcoustID (a mismatch rejects it and falls back to search).
  Among identically titled album tracks the closest duration wins.
- The "any source" search phase reuses the results of the "artist channel"
  phase instead of running the same ten queries again.

### Fixed — downloads and library
- A track whose worker crashed was reported as a success and its temp file
  could be copied into the library; it is now recorded as a failure.
- Albums that stopped early (Lidarr error, no release, path not mounted,
  permission denied, empty tracklist) wrote no log, so the scheduler retried
  them every cycle. An empty tracklist was reported as "already complete".
- A queued album could vanish when a manual or playlist download took the
  slot first; a Lidarr grab of an album already downloading stayed
  "Queued" in Lidarr forever.
- One error in the scheduled check stopped the scheduler until restart.
- Vinyl-style track numbers ("A1") made tracks download again every run.
- A non-numeric track number in a manual download blocked all downloads
  until restart.
- Skipping a track during conversion could leave a temp file in the album.
- Bans now match the video, not the exact URL form.
- Failures caused by a broken ffmpeg no longer push tracks into retry
  backoff or "give up" them.
- Loudness normalization broke opus downloads and did nothing for m4a; it is
  now a separate pass that can never mark ffmpeg as broken.
- opus is no longer advertised as working without ffmpeg (YouTube serves it
  in WebM, which needs remuxing).
- A single corrupt source no longer disables audio conversion until restart.
- An AcoustID outage no longer makes every candidate "unverified" (all of
  them were downloaded and thrown away); fixing an invalid AcoustID key works
  without a restart.
- Titles with typographic apostrophes or accents ("Don’t", "Déjà Vu",
  "Beyoncé") no longer fail to match; tracks shorter than 15 s can match.
- Very long (e.g. Japanese) titles no longer fail with "File name too long".
- Renamed albums no longer appear twice in the history.
- A failed sync page no longer removes albums from the missing list.
- **Downloads were deleted** when `LIDARR_PATH` equals `DOWNLOAD_PATH`, and
  the cleanup after a library copy removed the **whole artist folder** —
  including another album still waiting for Lidarr or one whose copy had
  failed. Now only the finished album's folder is removed, and only when
  the files really went to a different library.
- A manually queued album was lost when the container restarted in the
  middle of its download; it is now put back in the queue. "Clear queue"
  keeps the album that is downloading, and an album that finds the slot
  busy keeps its place instead of going to the back.
- The startup yt-dlp update no longer restarts the app in the middle of a
  download; it waits for the download to finish.
- A full download disk no longer counts as a failure of every track (which
  backed them off or made them give up for good).
- Clearing or dismissing logs no longer makes recently failed albums look
  untried, which made the next check queue them all again.
- A scheduler interval of 0 froze the settings save and the app's start-up;
  the interval is now at least one minute.
- After "Clear history" the playlist watch no longer downloads every
  watched video again, and it no longer starts imports while the queue is
  paused or a restart is pending.
- Deleting a track from the history also deletes the library copy and its
  `.lrc` lyrics file.
- With auto-download off, the scheduler sent the same "Found N missing
  albums" notification every cycle; now only new albums are announced.
- Stopping an artist import while a release waited for the download slot
  counted that release as done.

### Fixed — settings, API and integrations
- Settings could be wiped by two toggles at the same time or a crash while
  saving; `config.json` is now written atomically.
- `LIDARR_URL` / `LIDARR_API_KEY` / `DOWNLOAD_PATH` set in the environment
  are no longer frozen into `config.json` by the first save.
- Invalid settings return a clear error instead of a server error or being
  stored as text (`"false"` was treated as on).
- The Lidarr API key is no longer returned by `/api/config` or the export.
- Restore and restart are refused while a Lidarr download-client job runs.
- Lidarr commands no longer retry for 35 s on errors that can't succeed.
- Ntfy notifications showed raw JSON and ignored title and priority.
- Telegram/Discord/ntfy tokens no longer appear in the logs; Telegram no
  longer rejects messages with a backslash or a long failure reason.
- Removing a failed job from Lidarr's history no longer lets Lidarr grab the
  same album again immediately; removing a downloading job stops it.
- Error pages are no longer embedded as cover art.
- "Recent imports" on the YouTube page was always empty.
- **Security:**
  - Other websites you visit can no longer send commands to the app
    (cross-site requests to the API are refused).
  - `GET /api/config` and the config export no longer reveal the
    notification tokens, the Discord webhook, the AcoustID key or the PO
    token; they show as `********` and saving the mask keeps the stored
    value.
  - The Ntfy test sends the saved token only to the saved server.
  - The Telegram token and Discord webhook no longer appear in the error
    message of a failed notification test.
  - Preview and thumbnail errors are served as plain text, never as a
    page.
- Restoring a backup that lacks the app's tables is refused instead of
  breaking the app until the file is removed by hand.
- Removing a queued Lidarr grab, or clearing the queue, also removes its
  job from Lidarr's download-client view.

### Fixed — interface
- A queue of thousands of albums showed up empty on the Downloads page
  (one Lidarr call per album before anything appeared), so it could not
  be cleared. The queue now loads from the local cache in one query and
  albums Lidarr can't resolve are listed as "Album #id" (issue #95).
- Many UI bugs found in an audit: Save reporting success on errors,
  double-submits (manual downloads, add to queue, toggles), XSS through
  server messages and cover URLs, Esc/focus handling in dialogs, keyboard
  access, contrast in the light theme, layouts overflowing on phones,
  polling that kept running in background tabs, the Logs "All" view hiding
  entries, insights labels unreadable on phones, and more.
- Design review of 2.0: the queue badge and "downloading" dot no longer
  cover the Downloads icon in the compact sidebar and the phone tab bar;
  frosted bars and toasts are opaque enough to read over busy content; the
  four status tiles no longer leave one orphan tile on tablets; the
  floating selection bar no longer hides the last row of albums; the
  YouTube link field no longer clips its placeholder on phones; the list
  view on phones shows the missing-track count instead of cutting it off;
  table actions line up; unit labels in Settings no longer touch the card
  edge; empty states are less tall on phones; links such as
  `/settings#audio` open the right section; the retry dialog keeps each
  field and its button on one row on phones.
- The queue counter counted up from 1 on every refresh with 1,000+ albums
  queued in locales that write "1.234".
- Faster with big libraries: the Library loads a slim album list (about a
  tenth of the data), the History page is indexed, the Logs page loads
  candidate details in one query, and the live download stream resends the
  queue only when it changes.

### Fixed — Docker
- `docker stop` killed the app after the timeout instead of stopping it
  (exit code 137, possibly mid-write): the image now runs under an init
  process that forwards the stop signal.
- The repository's `docker-compose.yml` now matches the README: the web UI
  is published on the whole LAN (so Lidarr on another machine can use the
  download-client bridge and phones can open the app), and `LIDARR_PATH`
  defaults to `/music`, the library mount.

## 1.9.2

### Fixed
- **MusicBrainz tags are no longer mislabeled, so external taggers accept
  the files again** (#93). `MusicBrainz Release Track Id` carried the
  *recording* id — the same value already in the `UFID` frame — and the
  release-specific track id was written nowhere at all. Taggers that check
  that id against the release's tracklist found no match and refused to
  write any tags. The release-track id now goes in that frame, the recording
  id stays in `UFID` and also gets its own `MusicBrainz Recording Id`. Both
  ids come from Lidarr, so nothing extra is fetched.
- **Two tag names nothing could read** — `MusicBrainz Album Release Group
  Id` and `MusicBrainz Release Country` were not the names taggers look for,
  so the release group and release country were silently ignored by every
  player and tagger. They are now written as `MusicBrainz Release Group Id`
  and `MusicBrainz Album Release Country`.
- **The album artist's id is now also written as `MusicBrainz Album Artist
  Id`**, not only as `MusicBrainz Artist Id`.
- **Opus files get the release-track id too** (`musicbrainz_releasetrackid`).
  Vorbis Comments name these tags the other way round from MP3, so Opus was
  already labeling the recording id correctly and only lacked this one.
- **Re-tagging a file cleans up after the old versions** — the wrongly named
  tags are removed before writing, so a file tagged by an earlier release
  doesn't keep a stale value alongside the correct one. If Lidarr has no
  release-track id for a track, the tag is left out rather than filled with
  the recording id.
- **`tools/fix_metadata.py` repairs files you already downloaded.** It used
  to write the recording id into the release-track tag itself, and only
  looked at the album id — so it would not have touched a single affected
  file. It now detects a wrong release-track id, moves the recording id to
  its proper tags and migrates the renamed ones. Its per-track lookup was
  also comparing Lidarr's track number as text against the file's as a
  number, so no recording id was ever applied; that is fixed too.

## 1.9.1

### Added
- **Ntfy push notifications** (Settings → "Ntfy Notifications", env
  `NTFY_ENABLED` / `NTFY_TOPIC`, default off): a third notification channel
  alongside Telegram and Discord, using [ntfy](https://ntfy.sh) — an
  open-source HTTP pub-sub service you can self-host or use through the
  public server, with apps for Android, iOS and the browser. Set a topic
  and you get push notifications on your phone, with no bot to register and
  no webhook to create. Supports a custom server (`NTFY_URL`, default
  `https://ntfy.sh`), an optional bearer token for protected topics
  (`NTFY_TOKEN`), a default priority (`NTFY_PRIORITY`) and the same
  per-event filters as the other channels — download started, download
  success/partial, import success/partial and album errors. A "Send Ntfy
  test" button verifies the setup before you save it.
  (#92 — thanks @pheonix14)

## 1.9.0

### Added
- **Insights dashboard** (`/insights`): a new analytics page with
  dependency-free inline-SVG charts — downloads over time (successful vs
  failed per day), overall success-rate donut, audio-quality distribution
  (from the per-track source format) and your most-downloaded artists —
  plus headline stats (tracks attempted, success rate, albums, artists,
  total listening time). Pick a 7 / 30 / 90 / 365-day window.
- **Bulk actions on the library**: select multiple missing albums with the
  new per-album checkboxes (in every view — cards, list and table) and queue
  them all at once from a floating action bar, instead of adding them one by
  one.
- **Backup & Restore** (Settings → Import / Export): download a consistent
  snapshot of the whole database (settings, history, queue) as a single
  `.db` file, and restore it later by uploading it. The restore validates
  the file, swaps the database atomically and restarts the app; it's
  refused while a download is in progress to avoid corruption.

### Improved
- **The container log is readable again.** Every line now carries a
  timestamp, warnings and errors are marked with an icon so they stand out,
  and a handful of milestones (ready, album started, album finished) get one
  too — the rest stays plain. Consecutive identical lines are collapsed into
  a single "repeated N×" note: the periodic Lidarr sync used to print the
  same sentence hundreds of times in a row, and now only speaks up when the
  result actually changes. ffmpeg postprocessing failures are no longer
  printed twice (once by yt-dlp and once by us), the ten-line schema
  migration chatter is a single line, and Flask's duplicate startup banner
  is gone. Startup and each album download are separated by a blank line
  and read as their own block, with the steps of a download indented
  under the album they belong to.

- **Settings now explains it when this machine cannot convert audio.** The
  app already detected the problem, but only mentioned it in the log, where
  an errno is no help. A panel now appears (only when there is something to
  act on) saying what fails, what it means, whether downloads still work,
  and how to fix it — including the one fix that can be applied from inside
  the app: switching Audio Format to m4a/opus, which YouTube serves
  natively so nothing needs converting. The panel always states a verdict,
  good or bad, and shows the detected architecture and audio format, so
  the Re-check button always answers rather than leaving you guessing.
  `/api/health` reports `ffmpeg_ok`.

### Fixed
- **Tracks that can never be found stop being retried forever** (#90). A song
  that simply isn't on YouTube failed identically on every scheduler cycle,
  forever. Each consecutive failure now doubles the wait before that track is
  tried again (capped at 30 days), so the futile work decays instead of
  repeating daily — but it is still retried eventually, in case the track
  shows up later. Set *Max Retries per Track* to give up for good instead.
  Adding an album to the queue by hand always retries everything immediately.
- **Albums with nothing to download no longer cost a full round of API
  calls.** The "what needs downloading" check now runs *before* the cover-art
  fetch, the per-track artist lookups and the YouTube Music album
  resolution, so an album that is already complete (or fully backed off)
  exits immediately instead of burning those every cycle. Per-track artist
  lookups are also limited to the tracks actually being fetched.
- **The ffmpeg check now matches what yt-dlp actually runs.** The probe
  that decides whether audio conversion is possible wrote its test file
  without `-movflags +faststart`, which yt-dlp appends to every output it
  produces. On hosts where that is the operation that fails, the probe
  passed while every real conversion failed, so each track still ran the
  full format-selector cascade before falling back. The probe now uses the
  same flags, a single failure is enough to stop the cascade (no client or
  selector can make ffmpeg able to write its output), and concurrent
  downloads notice as soon as another track has proved it. Loudness
  normalisation, which needs a re-encode, now warns once and downloads
  without it instead of failing every track.
- **Downloads survive a broken/emulated ffmpeg.** On hosts where ffmpeg
  can't write output files (e.g. an emulated CPU architecture, or a
  download filesystem returning ENOSYS for the mp4 muxer), audio conversion
  failed for every track. The app now probes ffmpeg once at first download
  and, when conversion isn't possible, downloads the native m4a/opus stream
  directly with no ffmpeg step — so downloads still succeed, without the
  endless "Postprocessing: Error opening output files" retry loop that
  previously had to be stopped by hand.
- **Quiet yt-dlp plugin loading.** The bgutil PO-token provider registered
  under both of yt-dlp's plugin mechanisms, printing an alarming
  "PoTokenProvider ... already registered" traceback on the first download.
  Plugins are now loaded once at startup with that harmless message
  suppressed; PO-token support is unaffected.

## 1.8.8

### Added
- **First-run setup wizard** (`/setup`): a short guided flow that tests the
  Lidarr connection (and explains the `LIDARR_URL`/`LIDARR_API_KEY` env vars
  when it can't reach it) and lets you set your download/library folders.
  Unconfigured instances are sent here automatically (skippable).
- **Per-track audio quality report**: the download history now shows the
  actual YouTube source stream each track was downloaded from — format id,
  container and bitrate (e.g. `140 · m4a · 128 kbps`) — so it's obvious at a
  glance when a track came from a low-bitrate source. Stored per track
  (schema v10).

### Improved
- **Shared UI component system** (`static/components.css`): a consistent set
  of buttons, badges, inputs, cards, modals and toasts (`.ui-*`) used by the
  new wizard and adopted across the retry UI, so the interface stays visually
  consistent instead of drifting per page.

## 1.8.7

### Added
- **Installable web app (PWA)** — the UI now ships a web manifest and a
  minimal service worker, so you can "Add to Home Screen" on Android/iOS
  and run it as a standalone app with its own icon and theme color.
- **ReplayGain tags** (Settings → "ReplayGain Tags", env `APPLY_REPLAYGAIN`,
  default off): measures each track's loudness with ffmpeg and writes
  `REPLAYGAIN_TRACK_GAIN`/`PEAK` tags (MP3/M4A/Opus) so players like
  Jellyfin/Navidrome can normalize volume **without re-encoding** the audio
  — non-destructive, unlike Loudness Normalization.
- **Synced lyrics `.lrc` sidecars** (Settings → "Save Synced Lyrics", env
  `SAVE_LYRICS`, default off): fetches time-synced lyrics from
  [LRCLIB](https://lrclib.net) and writes a `.lrc` next to each track (falls
  back to plain lyrics), so Jellyfin/Navidrome/Plex can display lyrics.

### Improved
- **Settings page is searchable and collapsible** — a search box filters
  options live as you type, and each section can be collapsed (state
  remembered per section), so the long settings page is much easier to
  navigate.

## 1.8.6

### Added
- **Per-track artist for compilations** (Settings → "Search Artist Source",
  env `SEARCH_ARTIST_SOURCE`, default `album`): on compilation albums Lidarr
  sets the album artist to "Various Artists", so the old YouTube search
  (`Various Artists - <title>`) matched nothing. The app can now resolve
  each track's real artist via MusicBrainz and/or iTunes and search for
  `<track artist> - <title>` instead, falling back to the album artist when
  it can't be resolved. Default keeps the previous album-artist behavior.
  (#86 — thanks @aki-ks)

### Fixed
- **Third-party API requests now send a proper `User-Agent`** — MusicBrainz,
  AcoustID and the Cover Art Archive require an identifying User-Agent;
  requests now carry the real app version, avoiding throttling/rejection.
  MusicBrainz lookups are throttled to 1 req/s and retried with backoff on
  `503`/`Retry-After`. (thanks @aki-ks)

## 1.8.5

### Fixed
- **Playlist import progress is restored again after a page reload** —
  reloading the YouTube import page while a playlist was downloading left
  the progress panel blank and the live updates disconnected (a regression
  from the 1.8.4 per-import id change: the resume check still assumed the
  old "playlist = album id 0" marker). It now recognizes an in-progress
  import and re-attaches its progress and live stream.
- **Retrying failed tracks from playlists imported before 1.8.4 now works**
  — those imports were all stored under the shared internal id `0`, so
  their retry hit *"No album context available."* A one-time migration
  reassigns each old playlist to its own id (in both the download records
  and the logs), so their failed tracks can be retried into the right
  folder like new imports, and distinct playlists stop colliding in the
  history.
- **The manual-download endpoint returns a clean error for a malformed
  request** — a non-numeric `album_id` now yields a normal "invalid
  request" response instead of a 500.

### Changed
- Playlist import ids are allocated race-safely (reserved under the queue
  lock, counting both download records and logs), so two imports can't
  collide even back-to-back.

## 1.8.4

### Fixed
- **Failed tracks from a YouTube playlist import can now be retried** (#83):
  playlist imports used to share `album_id = 0`, so the manual "search &
  select" retry couldn't resolve a context and returned *"No album context
  available. Please re-download the album first."* Each import now gets its
  own id, and its retry rebuilds the context from the stored record and
  re-downloads into the same folder — no Lidarr album required. Different
  playlists no longer collide in the history / retry views.

## 1.8.3

### Added
- **Save YouTube playlist imports to the music library** (Settings →
  Download Options, env `PLAYLIST_TO_LIBRARY`, default off): a "Playlist
  creation from YouTube" import can now be written into your Lidarr music
  library (`LIDARR_PATH`) instead of only the download folder, and a
  path-based Lidarr library scan (`DownloadedAlbumsScan`) is requested
  when it finishes — so the tracks show up in Jellyfin (after its scan)
  and Lidarr imports whatever it can match (#79). Off keeps the previous
  download-folder-only behavior.

### Fixed
- **Manual / playlist / retry downloads no longer fail with "Requested
  format is not available"** (#80): every single-URL download path
  (manual track download, the failed-track retry, and YouTube playlist
  import) now goes through the same multi-client / multi-selector fallback
  as the automatic album download — trying `web`/`ios`/etc. and looser
  selectors — instead of a single `bestaudio` attempt on the configured
  `android` client (which yt-dlp often can't satisfy without a PO token).
  The format override, cookies and PO tokens apply to these paths too.
- **The download-retry button no longer navigates away from the Downloads
  page** (#78): it opens the search/paste-a-link retry overlay in place,
  so you can retry one failed album after another without being bounced to
  the home page and back.
- **Cookies "Test" no longer misreads real exports as logged out**: the
  signed-in check parses the file with yt-dlp's own cookie jar, which
  understands the `#HttpOnly_` line prefix browsers and yt-dlp use for
  HttpOnly cookies — `LOGIN_INFO`, the login marker, is one of them. The
  verdict now mirrors yt-dlp's own `_has_auth_cookies` (`LOGIN_INFO` +
  a SAPISID-family cookie), and the rotated-session case gets its own
  diagnosis: account cookies survive YouTube's rotation while
  `LOGIN_INFO` is cleared (and yt-dlp rewrites the file after every run),
  so the Test now says the session was rotated/invalidated and to
  re-export from a private window — instead of generic export advice.
- **The yt-dlp Format Override is honored by the manual track download
  path too** (it previously always forced `bestaudio/best` — thanks
  @Gazz1e), and the override now rides the first selector with a
  slash-fallback (`141/bestaudio/...`): a video that doesn't expose the
  format falls back in the same request instead of sweeping every player
  client per track. Web-family clients — the ones that expose premium
  formats like 141 — are tried first when an override is set (on the
  manual single-track path too, which otherwise stayed pinned to the
  configured `android` client and could never see the format), and the
  "List formats" tester walks the same client chain the download path
  uses (including the music clients for a `music.youtube.com` URL). With
  no override the behavior is unchanged.
- **The yt-dlp updater now offers the "Restart App" step** after
  installing a new version: the button's success handler was immediately
  reset by its own `finally` block, so the freshly-installed yt-dlp was
  never applied and a second click just hit the rate limit.
- **The "yt-dlp updater" / cookies-test UI no longer overflows on
  mobile**: the format-tester result box wraps long error text and video
  titles (it was being clipped invisibly by the page's `overflow-x:hidden`
  at ~360px), the format list scrolls when long, format-ID chips use a
  calm style instead of the page's animated primary button, the "List
  formats" button is disabled while a lookup is in flight (no racing /
  stale results), Enter submits the URL field, and that diagnostic field
  no longer flags the form as having unsaved changes.
- **Concurrent Album Downloads out-of-range values are clamped to 1–5**
  in config load, so an env/file value outside the range can't render the
  Settings dropdown blank and then silently save back `1` over it.
- **Download-client API-key check no longer 500s on a non-ASCII key**:
  the timing-safe comparison now runs on bytes (`hmac.compare_digest`
  raises `TypeError` on a non-ASCII `str`), returning a clean credential
  rejection instead of an unhandled error.
- **Stopping a download no longer discards a manual/scheduler album's
  finished tracks**: the "drop everything, report nothing" stop semantics
  now apply only to Lidarr download-client grabs; manual downloads import
  and log the tracks that completed, as before. The engine reports a stop
  consistently on every exit path, so a stopped client grab can never
  surface as a blocklist-worthy failure.
- **Queue dispatch no longer blocks head-of-line**: a non-client album
  waiting for the busy foreground slot doesn't hold back client albums
  (with free concurrency slots) queued behind it.
- **Background client jobs are visible on the dashboard** when the
  foreground is idle, and the skip-track button targets the download being
  shown. Client jobs always run in their own state container, created from
  a single state factory so per-download fields can't go stale.
- Hot-path and duplication cleanups: the Newznab/SABnzbd endpoints load
  the config once per request (and the indexer auto-refresh checks its
  debounce before touching the config); SABnzbd queue progress is a cheap
  status tally instead of a deep copy under the queue lock; the
  retry-cooldown window comes from one shared helper across the scheduler,
  feed exclusion, grab refusal and release-guid bucketing.

## 1.8.2

### Added
- **Configurable yt-dlp format** (Settings → "yt-dlp Format Override", env
  `YTDLP_FORMAT`): force a specific stream such as `141` (256 kbps AAC) for
  higher-quality audio with a YouTube Premium account, instead of the
  default best-audio selection. The override is tried first and the
  built-in smart selectors remain as a fallback when the requested format
  isn't available for a video (#58, building on Gazz1e's `supportformat141`
  fork). A "List formats" tester sits next to the field: paste a YouTube
  URL/ID and it shows that video's available audio format IDs (codec,
  bitrate, size); click one to drop it into the override.
- **Concurrent album downloads in Download Client mode** (Settings → Lidarr
  Download Client → "Concurrent Album Downloads", env
  `DOWNLOAD_CLIENT_CONCURRENT_ALBUMS`, default 1): download several
  Lidarr-grabbed albums at once (1–5). Each job tracks its own per-track
  progress so concurrent downloads don't collide, and Lidarr's SABnzbd
  queue still reports per-album status.

### Changed
- **Library auto-refresh on indexer activity**: when Lidarr RSS-syncs or
  searches the Newznab indexer — which happens right after a new artist or
  album is added — a background missing-albums sync is triggered
  (debounced, and only when Lidarr is configured) so newly-added albums
  show up in the app and the indexer feed without waiting for the periodic
  sync loop.

### Fixed
- **Forbidden-word filtering is now robust and case-insensitive**: built-in
  and custom words are merged, stripped, lower-cased and de-duplicated
  through a single helper, so a built-in/API/env word with stray casing or
  whitespace is honored (and a null value no longer risks breaking the
  search path). The default list is consolidated into one constant and
  aligned with the Settings UI (now includes "reaction").

## 1.8.1

### Fixed — Lidarr download-client bridge
- **RSS grabs are no longer rejected as "larger than maximum allowed
  size"**: the Newznab feed estimates release size from the configured
  output bitrate and a conservative track length instead of a flat
  8 MB/track, and finished downloads report their real size to the SABnzbd
  history instead of a 100 MB placeholder.
- **The indexer feed no longer goes empty after a manual/scheduler
  download**, which made Lidarr's indexer test report "no results in the
  configured categories": the feed now hides only albums the download
  client itself handled within the retry cooldown (plus in-flight ones),
  not every album with a recent log.
- **Grabs no longer get blocklisted by Lidarr**: a grab is refused only
  after a recent *client-job* failure (not a manual/scheduler attempt); a
  user stop on any stage drops the job instead of reporting a failure; an
  empty result is reported as failed rather than a "Completed" job with no
  files.
- **No more double imports**: the queue processor passes its
  client-vs-normal routing decision through explicitly, so it can't race
  the in-memory job registry.
- A failed enqueue during a grab now rolls the job back instead of leaving
  the album mapped but never downloaded.
- Newznab search falls back to the next-best match when the top match is
  excluded; release titles no longer show a literal `(None)` year; release
  dates parse full ISO timestamps and stay in UTC.
- Constant-time comparison for the download-client / indexer API key.

### Fixed — YouTube downloads & authentication
- **Cookies "Test" now verifies a real YouTube login**: it requires a
  `LOGIN_INFO` cookie scoped to `youtube.com` (a google.com-only export is
  treated as logged out by YouTube) and tells you to re-export from a
  youtube.com tab when it's missing — so age-restricted ("Sign in to
  confirm your age") tracks can actually be downloaded.
- **PO-token provider "Test" now does a real check**: it queries the bgutil
  provider's `/ping`, confirms the response is genuinely a bgutil provider
  and reports its version, instead of reporting success for any HTTP
  response (even a 404 or an unrelated server).
- **Better PO-token handling for "format not available" (#64)**: web-family
  clients (the only ones that consume PO tokens) are tried before the
  default client when a manual token or bgutil provider is configured, and
  downloads log which `player_client` succeeded plus the PO-token state on
  failure.
- The "format gated behind sign-in" hint is shown only when the final
  attempt actually was a format error.

### Fixed — audio quality
- **AcoustID no longer over-rejects good audio**: a near-perfect acoustic
  score (configurable `acoustid_accept_score`, default 0.98) is accepted
  even when the recording MBID differs (same track, different
  release/edition), instead of being discarded as a mismatch (#58).

### Fixed — library & paths
- **Cover art / library writes to an unmounted `LIDARR_PATH`** now report
  one clear "not mounted — fix it in Settings" error and are skipped,
  instead of a confusing raw `Errno 13` from trying to create a host path
  (#71).

### Changed
- `load_config()` caches the parsed config (invalidated on save, and not
  cached in env-only mode) to avoid re-reading `config.json` on every
  Lidarr poll; single-album lookups use an indexed primary-key query.
- New configurable keys: `acoustid_accept_score`.

## 1.8.0

### Added
- **Lidarr download-client bridge** — the app can now be configured inside
  Lidarr as a native **Newznab indexer + SABnzbd download client**, so Lidarr
  searches, grabs and imports automatically. Includes retry-cooldown
  protection against infinite re-grab loops, and the job registry is
  **persisted to SQLite** so downloads survive a restart.
- **Automatic YouTube PO tokens** via a bundled
  [bgutil provider](https://github.com/Brainicism/bgutil-ytdlp-pot-provider)
  sidecar (helps with "Sign in to confirm you're not a bot" /
  format-unavailable), plus an optional manual `po_token` field and a
  **Test** button for the provider URL.
- **Loudness normalization** (EBU R128, −14 LUFS) as an opt-in download option.
- **"Unban All"** button on the logs page (URL Banned filter).
- **Health endpoint** `/api/health` + Docker `HEALTHCHECK`.
- **GitHub Actions CI** running `pyflakes` + `pytest` on every push/PR.

### Improved
- YouTube matching now prefers the audio/Topic upload over a music video.
- AcoustID verification accepts a high-score recording from the **expected
  release group** when the exact recording id isn't matched (fewer false
  rejections of the right song).
- Clearer errors when `DOWNLOAD_PATH` is unset or the Lidarr library path
  isn't mounted/writable.

### Fixed
- Tagging crash when Lidarr returns a null `releaseDate`/`trackCount`.
- V5→V6 DB migration made idempotent (could block startup on some DBs).
- SSE progress stream no longer holds the global lock across blocking Lidarr
  HTTP calls, and snapshots track state safely.
- Guards against malformed/missing JSON and Lidarr error responses on the
  queue-reorder, album-details and add-to-queue endpoints.
- SQLite connection leak in the background sync worker.
- TOCTOU race when starting manual/playlist downloads.
- Numeric config values from `config.json` are coerced with safe fallbacks.
- Download-client "Busy" result re-queues instead of failing the grab.
