(function (root, factory) {
    if (typeof module === "object" && module.exports) module.exports = factory();
    else root.ErrorHelp = factory();
})(typeof self !== "undefined" ? self : this, function () {
    "use strict";

    var YOUTUBE = { href: "/settings#sec-youtube", label: "YouTube access settings" };
    var AUDIO = { href: "/settings#sec-audio", label: "Audio settings" };
    var MATCHING = { href: "/settings#sec-search", label: "Search settings" };
    var PATHS = { href: "/settings#sec-paths", label: "Path settings" };

    var RULES = [
        [/disk is full|no space left/i, "The download disk is full",
            "Free some space, then press Resume in the queue."],
        [/not a bot|too many requests|http (error )?429|blocked this ip|refused requests from this ip/i, "YouTube is blocking this server",
            "It usually clears after a few hours. Uploading a fresh cookies.txt or slowing the downloads down helps.", YOUTUBE],
        [/age-restricted/i, "This video is age-restricted",
            "Upload a cookies.txt exported while signed in to YouTube.", YOUTUBE],
        [/403 forbidden/i, "YouTube refused the download",
            "Uploading a fresh cookies.txt usually fixes it.", YOUTUBE],
        [/no downloadable audio format|requested format is not available/i, "YouTube offered no audio for this video",
            "Update yt-dlp and upload a cookies.txt, then retry.", YOUTUBE],
        [/audio conversion failed for this video/i, "This video's audio could not be converted",
            "Choose another video for this track."],
        [/audio postprocessing failed/i, "The app cannot convert audio on this machine",
            "Downloads keep failing until this is fixed. Switching the format to M4A avoids the conversion.", AUDIO],
        [/video unavailable|not available on youtube|private video/i, "The video is no longer available",
            "Choose another video for this track."],
        [/acoustid verification failed/i, "No video had the right recording",
            "The app listened to the results and none was this track. If you know the right video, choose it yourself."],
        [/no suitable youtube match/i, "Not found on YouTube",
            "No result had a matching title and length. Choose the video yourself, or relax the search filters.", MATCHING],
        [/min_match_score/i, "No video looked similar enough",
            "Choose the video yourself, or lower the minimum match score.", MATCHING],
        [/^all \d+ track\(s\) failed/i, "No track could be downloaded",
            "The reason for each track is listed next to it in the log."],
        [/all candidate downloads failed|download failed after all/i, "Every download attempt failed",
            "Retry later. If it keeps happening, update yt-dlp.", YOUTUBE],
        [/lidarr authentication failed/i, "Lidarr refused the API key",
            "Copy the key from Lidarr › Settings › General into LIDARR_API_KEY, then restart the app."],
        [/lidarr_(url|api_key) not configured/i, "Lidarr is not set up yet",
            "Set LIDARR_URL and LIDARR_API_KEY in your Docker configuration, then restart the app."],
        [/cannot connect to lidarr|lidarr request timed out|lidarr answered with an error/i, "Lidarr is not answering",
            "Check that Lidarr is running and that LIDARR_URL is right, then retry."],
        [/no tracklist available|no valid releases/i, "Lidarr has no track list for this album",
            "Refresh the album in Lidarr, then retry."],
        [/download_path is not set|is not mounted/i, "The download folder is not available",
            "Check the folder and its Docker volume.", PATHS],
        [/permission denied/i, "The app cannot write to the folder",
            "Give the container's user write access to the folder, then retry."],
        [/no download progress/i, "The album got stuck and was stopped",
            "Retry it. If it happens often, check the connection to YouTube.", YOUTUBE],
        [/^(internal )?error:/i, "Something went wrong inside the app",
            "Retry. If it happens again, report it with the technical details."]
    ];

    function describe(text) {
        var raw = String(text || "").trim();
        for (var i = 0; i < RULES.length; i++) {
            if (RULES[i][0].test(raw)) {
                return { title: RULES[i][1], fix: RULES[i][2], link: RULES[i][3] || null, raw: raw };
            }
        }
        return null;
    }

    function title(text) {
        var known = describe(text);
        return known ? known.title : String(text || "").trim() || "Failed";
    }

    function html(text) {
        var esc = UI.escape;
        var known = describe(text);
        if (!known) return '<div class="ui-why"><p class="ui-why-title"><bdi>' + esc(title(text)) + "</bdi></p></div>";
        return '<div class="ui-why"><p class="ui-why-title">' + esc(known.title) + "</p>" +
            '<p class="ui-why-fix">' + esc(known.fix) +
            (known.link ? ' <a href="' + known.link.href + '">' + esc(known.link.label) + "</a>" : "") + "</p>" +
            "<details><summary>Technical details</summary><code>" + esc(known.raw) + "</code></details></div>";
    }

    return { describe: describe, title: title, html: html };
});
