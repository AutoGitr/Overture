# Changelog

## Unreleased

### 🐛 Bug fixes

- **Collections:** A title that a sync adds to or takes out of a collection on Jellyfin or Emby stays so when the server scans its libraries at the same time. Jellyfin could undo the change until the next sync.
- **Collections:** A sync keeps the collections Plex, Jellyfin or Emby leaves out of its list, as it can while it starts, unless the server says it does not hold them. It took them for deleted.
- **Collections:** A group's separator takes over an empty Plex collection of its title that Overture does not manage, such as its own from before. Its sync failed with "One of its libraries already has a collection titled ...".
- **Operations:** The popup keeps up with a fast run. It drew every log line one by one, so a Renamer scan, sync, assets run or audit looked several times slower than it was unless its lines were hidden, and the time stood still or counted on after the run had ended. A finished run now shows the time it took on the server.
- **Operations:** A Renamer scan or audit that finds a lot runs faster, as its findings are saved together instead of one by one.
- **Sync:** Syncing a library that changed little is several times faster, as it reads titles and their files many at a time and saves only those that changed.

## 0.10.0 - 2026-12-29

### 🚨 Breaking Changes

- **API:** Monitor titles with `PATCH /api/library/items` and remove them from Overture with `POST /api/library/items/removal`. Both take one or many `item_ids` and answer with those they found. They replace `PATCH /api/library/items/{item_id}/monitored`, `DELETE /api/library/items/{item_id}` and `POST /api/library/items/bulk-operation`.
- **API:** Remove art and themes, of one or many titles or collections, with `POST /api/assets/removal`, which says in `errors` why one was refused. It replaces the `DELETE` routes ending in `/art`, `/art/{art_type}` and `/theme`, the bulk operations `artwork` and `themes` of titles, and `remove_artwork` and `remove_themes` of collections. `POST /api/art/removal-options` is now `/api/assets/removal-options`.
- **API:** Stop any running job with `POST /api/job-snapshots/{kind}/stop`. It replaces `POST /api/sync/stop`, `/api/assets/stop`, `/api/audit/scan/stop`, `/api/audit/fix/stop` and `/api/renamer/scan/stop`.
- **API:** Clear a run's result with `DELETE /api/job-snapshots/{run_id}`, instead of by its kind and end time.
- **API:** `POST /api/audit/fix`, `/api/renamer/rename` and `/api/renamer/delete` take a `run_id` and the places of its `findings`, instead of copies of them. A rename or delete notes each outcome in the run's results, not in its answer.
- **API:** `/api/schedules` holds every saved schedule and replaces `/api/assets/schedules` and `/api/sync/schedules`. Each has a `kind`, `assets` or `sync`, which you also send when you save one. The readiness check reports `schedules` in place of `asset_schedules` and `sync_schedules`.
- **API:** `POST /api/sync/run` syncs every library when `library_ids` is empty or left out, and refuses `null`. `GET /api/sync/status` is gone.
- **API:** The live connection `/ws` starts with a `realtime.snapshot` and takes no messages, so `client.resync` is gone. The API description lists every event and its type under `WebSocketEvents`.
- **API:** Live events of runs and downloads are now one `job` and one `download` event, in place of `sync.started`, `audit.completed`, `download.failed` and the like. `status`, `error` (a text), a run's `kind` and a download's `id` stand at the top of the event, not inside `job`.
- **API:** A `job` event always has its counts, including `settled`, and calls its findings `results` and `results_total`. It leaves out the number of log lines, which is the sum of `log_outcomes`. The snapshot's `jobs` have the same form.
- **API:** A `download` event's `target` names what it fills as `asset`, with `media_item_id`, `season_id` or `collection_id`. These replace `target_type`, `job_type` and `art_type`.
- **API:** Live events of titles are `library.items.monitored` and `library.items.removed`, in place of `library.items.changed` and `library.item.removed`. `library.item.upserted` no longer says what changed the title, and a full sync sends none: read the library again when the sync's `job` event says `completed`.
- **API:** `collection.updated` also covers monitoring, so `collection.monitored` is gone. `schedules.changed` carries no data.
- **API:** `GET /api/library/items` drops `total` and gives the hash of a poster or background as `file.hash`, not `file_hash`. A delivery of art or a theme drops `required` and `checked_at`.
- **API:** A season's poster is at `/api/library/items/{item_id}/local-image/season_poster` and `/provider-art?type=season_poster`, both with its `season_id`. They replace `/api/library/seasons/{season_id}/local-image` and `/provider-art`.
- **API:** A collection gives its templates, active dates, visibility and other choices in `rule` only. It drops `catalog_title` and `theme_writable`; `theme_unavailable` says why it can have no theme. Setting or removing its theme no longer answers with the `theme`.
- **API:** These collection routes are gone: `PATCH /api/collections/bulk-monitored`, which `POST /api/collections/bulk-operation` replaces, and `GET /api/collections/{collection_id}/theme` and `/adopt`.
- **API:** `GET /api/collections/arr-tags?media_type=` gives the tags of Radarr or Sonarr, in place of `/api/collections/tags/radarr` and `/tags/sonarr`.
- **API:** `/api/collections/capabilities` drops `smart`, `visibility`, `member_labels` and `arr`. Read `server_types` for whether a library is on Plex, and `/api/settings` for whether Radarr and Sonarr are configured. The fields a filter offers drop `library_status`, `labelled` and `free_values`.
- **API:** A collection's `copies` say for each media server whether it is up to date: `state` is `synced`, `behind` or `unconfirmed`, and `reason` says why. They replace `unsynced`, and include servers that hold no copy yet, whose `server_item_id` is `null`.
- **API:** `POST /api/collections` takes `items`, one or many collections and sets, and answers what became of each: `error` says why one was refused, and `art_error` why one was saved without its art. It also makes a group a set, in place of `new_set` of `PUT /api/collection-groups/{name}`, and follows a preset, in place of `POST /api/collections/presets/uses`.
- **API:** `GET /api/collections/presets` and `POST /api/collections/presets/file` list `items`, each with the `addition` to send to `POST /api/collections`, in place of `file` and `preview_url`. The gallery leaves out a preset this version cannot read, instead of naming it with a `problem`.
- **API:** A preset or collection file gives a collection's sort title and summary as `sort_title_format` and `summary_format` only.
- **API:** The OvertureDB entry of a title or collection is `catalog` in `/api/library/items/{item_id}/record` and `/api/collections/{collection_id}/record`. The three `/record` routes under `/api/catalog` are gone.
- **API:** A title and a TMDB preview give their video IDs as `youtube_id_overturedb` and `youtube_id_themerrdb`, in place of `GET /api/catalog/items/{item_id}/sources` and `GET /api/tmdb/{media_type}/{tmdb_id}/catalog`.
- **API:** Matching art answers with its `matches` and one `status` line that says what was found, or why nothing was.
- **API:** `/api/settings` clears a Radarr or Sonarr quality profile with `null`, and refuses `null` for a setting that always has a value. It drops `collections_supported` and each media server's `collections`, as every server keeps collections.
- **API:** `GET /api/auth/config` drops `oidc_enabled`, which `auth_mode` tells. `GET /api/themes/search` drops `thumbnail` and `url`. `/api/notifications` drops the kind `download`, for which no rule could be set.

### 🌟 Enhancements

- **Artwork:** The art of a title no sync has found, such as one added from TMDB, opens without searching every media server for it. The servers' own art is offered once a sync or a look for new media has found the title.
- **Collections:** A collection names each media server that is not up to date with it and says why: what changed since its last sync there, or what the server refused. Changing a default of its group or of all collections counts too. After this upgrade, the collections Overture manages show as not confirmed until their next sync.
- **Interface:** The sidebar's search and sort menus take typed letters to jump to a choice, as every other list does, and a list that has little room fits beside its field instead of covering it.
- **Operations:** The Assets tab starts once from the default order and choice of sources, as it stores them anew; what else you chose there is kept.
- **Operations:** A source is dragged by its handle alone, with a mouse as with a finger.
- **Operations:** A run that fails for an ordinary reason, such as a server that cannot be reached, takes one line in the log instead of a long error trace. `LOG_LEVEL=debug` still shows the trace.
- **Themes:** Downloading a theme asks YouTube once instead of twice, so YouTube limits downloads less soon.
- **Upgrades:** Starting an older version on a database a newer one upgraded says so and names the backup to restore, instead of ending in a long error.

### 🐛 Bug fixes

- **Artwork:** Matching a collection's art names the sources that could not be asked, instead of saying that nothing matches.
- **Artwork and themes:** Deleting an image or theme no longer ends in an error when its file is gone but a media server could not be told to refresh, and open pages show it gone.
- **Audit:** The reason a fix failed never shows a credential.
- **Audit:** Stopping a fix ends it as soon as the media server has answered the request on its way, instead of after the title it was fixing.
- **Collections:** A preset is saved whole or not at all. A refused one no longer leaves its group with changed settings, and one that is saved always follows OvertureDB's changes to it.
- **Collections:** Presets no library of yours can hold are listed as unavailable, instead of failing when they are added.
- **Collections:** Jellyfin and Emby titles whose dynamic range the server does not know no longer count as HDR.
- **Collections:** Images of Plex collections load when Plex is behind a reverse proxy that serves it under a path.
- **Collections:** A title that several conditions of Plex smart collections pick through Overture's own labels keeps all of those labels, instead of only the last, so it no longer drops out of the other collections. Labels no collection uses are removed.
- **Collections:** Collections that give their titles the same **Member label**, such as `{group}`, no longer take it from each other's titles at every sync.
- **Collections:** A collection that spans a server taken out of `MEDIA_SERVERS` can be synced, edited and deleted on the others, alone or with its group, and its missing titles requested.
- **Collections:** A collection that takes over a Plex collection with its title syncs when one is smart and the other regular, instead of failing every time.
- **Collections:** A set can merge TMDB franchises, and give merged values the name one of them had. It goes on past a collection it cannot save, names it in the log, and never gives a collection a title another one has.
- **Collections:** A group whose set cannot run, such as while TMDB is down, is saved without an error, and its collections still sync.
- **Collections:** An adoption that is refused changes nothing, instead of leaving the collection half adopted. An adopted collection shows as unsynced until its first sync.
- **Collections:** **Request missing** goes on when one library's titles cannot be requested, and names what failed. A sync reports it too.
- **Collections:** Members you picked by hand are kept when the collection was deleted on its server before the next sync, instead of lost.
- **Collections:** A server you add to a collection later is sent the members you picked by hand too.
- **Collections:** A smart collection that Plex and another server hold stays smart, instead of turning into a regular one at a library sync. One you make smart refuses hand-picked members at once, not only after its next sync.
- **Collections:** Deleting a collection, or taking it off its servers, goes on past a server that refuses, and names it.
- **Collections:** A collection in **Append** mode that takes over one a server already has with its title keeps the server's titles, instead of replacing them.
- **Collections:** When a step after a sync fails, such as automatic art, the log still says what the sync did on each server and what a server refused.
- **Collections:** One collection whose title gives no Radarr or Sonarr tag, such as a title in Japanese, no longer keeps the others from being tagged.
- **Collections:** A sync stopped halfway is no longer shown as done.
- **Collections:** Moving a collection to another group and editing its criteria in one save follows the new group's settings.
- **Collections:** Deleting a collection's theme shows what was deleted when a server refuses the rest.
- **Collections:** Deleting a group whose separator the server keeps says so, and shows at once what became of its collections.
- **Collections:** Exporting leaves out a collection or set whose library is gone, and says so, instead of failing.
- **Collections:** Choosing or forgetting a collection's theme leaves its queued artwork alone, and forgetting its artwork cancels the download still queued for it.
- **Collections:** A theme one server took before another refused it is recorded, so it shows as delivered there.
- **Collections:** A collection or set of movies on Jellyfin or Emby and shows on Plex can be smart, and offers visibility and member labels.
- **Collections:** Settings of a set, a group and missing titles that hold both movies and shows name only the Radarr or Sonarr that is configured.
- **Collections:** A preview of a collection's members hides once its criteria change, instead of showing what the earlier criteria picked.
- **Collections:** The **Members** link of a collection no longer also opens **Missing**, which asks TMDB and MDBList.
- **Collections:** The sync log names every library a deleted server collection covered.
- **Emby:** Titles get their content rating, ratings and release date from Emby 4.10 too, which sends them only when asked. The next full sync adds them, and criteria and sorting that use them then find titles.
- **Emby:** A new collection, or one whose titles change in the same sync, keeps the title, sort title and summary Overture gives it. Emby put the old ones back until the next sync.
- **Interface:** A collection changed while a sync runs, in this browser or another, shows its change at once.
- **Interface:** Auto-advance no longer takes you back when you open another page right after choosing art or a theme.
- **Interface:** Drafting another theme in the OvertureDB view keeps marking the theme OvertureDB has, instead of marking the draft as OvertureDB's.
- **Interface:** Back after the first choice for a TMDB title returns to the title in your library, instead of the TMDB page it replaced.
- **Interface:** Auto-advance goes on through a collection's art and theme when the sidebar's filters hide the collection.
- **Interface:** Artwork whose download failed while the browser was offline no longer keeps showing as chosen.
- **Interface:** Editing a new-media polling schedule while OvertureDB is off keeps what it downloads.
- **Interface:** A title OvertureDB says has no theme no longer shows its theme as missing in the catalog, and a catalog that cannot load says why.
- **Interface:** A show's season page no longer says "No seasons found" for a moment while the show is still loading.
- **Interface:** A filter that says nothing about the list shown, such as one for OvertureDB while it is off, neither narrows the list nor counts as active.
- **Library:** Looking for new media no longer counts as a full sync: it shows no message, holds no other operation back, reloads no list and keeps the last sync's result. A sync started meanwhile waits for it instead of being refused.
- **Library:** A title whose folder and IDs both changed on the server syncs as the title it now is, instead of failing at every sync.
- **Live updates:** Overture stays connected with thousands of downloads queued, instead of dropping every browser as it opens.
- **Notifications:** A rule for scheduled runs only is told of scheduled backups and OvertureDB syncs too.
- **Notifications:** Renaming or deleting files the Renamer found, or fixing audit results, no longer sends the notification of the finished run again.
- **Operations:** An Assets run asks an image host that rate-limits it again before it counts an image as no match.
- **Operations:** **Stop** ends a run at once, instead of when the title being worked on is done, and what it was writing is saved whole or not at all.
- **Operations:** An Assets run using Mediux gives a new season the poster of the Set the show already uses, instead of always the most downloaded one.
- **OvertureDB:** An export's report also names refused season posters and links that point at no image, instead of leaving them out unmentioned.
- **OvertureDB:** One artwork host that cannot be reached no longer fails the whole OvertureDB sync.
- **OvertureDB:** Contributing No theme over a theme says that it needs a reason, and contributing the theme ThemerrDB already gives no longer does.
- **Settings:** The Radarr and Sonarr quality profiles can be set back to **None**.
- **Storage:** Old run results and unused cached images are cleared out every night at 04:30, also when Overture is restarted every day.

## 0.9.0 - 2026-12-19

### 🚨 Breaking Changes

- **Artwork:** Overture contacts Mediux after this upgrade: opening the art tab of a title or collection looks its TMDB, IMDb or TVDB ID up on `api.mediux.io`. Turn **Show art from Mediux** off in Settings to prevent it.
- **API:** `tmdb_language_filter` in `/api/settings` becomes `art_language_filter`, as it covers Mediux's images too.

### 🚀 Features

- **Artwork:** The art tabs of titles and collections offer Mediux's posters, backgrounds and season posters beside TMDB's, with each creator's name. It needs no key.
- **Artwork:** **Mediux Sets**, on the art tab, shows every Set that covers a title or collection in full. Apply one at once, leaving out the images you click: a show's art and season posters, or a whole franchise's movies and collections, even movies not in your library yet. Tick which kinds of art to show.
- **Artwork:** Titles and collections link to their Mediux page, and the links beside a title wrap after six.
- **Collections:** **Automatic art** can take a franchise's art from Mediux.
- **Operations:** Mediux can be ticked as an art source of Assets runs, and local art matching finds the link of art that came from Mediux.
- **OvertureDB:** Art hosted on Mediux can be contributed to OvertureDB.

### 🌟 Enhancements

- **Collections:** A collection's page no longer shows its summary, like a movie's or show's; it is still set on its **Configure** tab.

## 0.8.1 - 2026-12-18

### 🌟 Enhancements

- **Plex:** A full sync takes less time on a server with many collections, as it reads the members of four at once.

### 🐛 Bug fixes

- **Jellyfin and Emby:** A full sync of shows with very many cast and crew members completes on a slow server too, instead of failing with a message that the server is unavailable.

## 0.8.0 - 2026-12-16

### 🚨 Breaking Changes

- **Install:** The Linux archive installs on Ubuntu 22.04, Debian 12 or another system with glibc 2.35 or newer, the oldest it is tested on. On RHEL 8 or 9, run Overture in Docker.
- **Media servers:** Overture stops at start when a listed server has a misspelt variable, such as `MEDIA_SERVER_PLEX_PATHMAP`, when `MEDIA_SERVERS` lists one server twice under two names, or when a Plex or Emby server has `MEDIA_SERVER_<NAME>_COLLECTIONS_PATH`, which only Jellyfin uses: fix or remove what the log names.
- **TMDB:** TMDB's API key in `TMDB_READ_ACCESS_TOKEN` stops Overture at start: use the API Read Access Token from the same page.
- **API:** A request that breaks a rule is always answered with 422, where some answered 400; a schedule name already in use, and an action a media server has no support for, are answered with 409.
- **API:** A season's `file_count` becomes `episode_count`, the number of its episodes, and a set dimension in `/api/collections/capabilities` has no `smart_only`.
- **API:** `POST /api/collections` and `PUT /api/collections/{id}` take a collection's order, visibility, templates, active dates and `delete_when_inactive` only in `rule`, beside `title`, `collection_group` and `tmdb_collection_id`. `sort_title` and `summary` become `sort_title_format` and `summary_format` there, with `{` and `}` doubled to keep them as written. `rule` now also takes the settings of a collection its group's set makes, as long as its criteria stay the set's. In `set_visibility` of `POST /api/collections/bulk-operation`, null inherits the group's or global default.
- **API:** The answer of `POST /api/collections/bulk-operation` has no `skipped`, which was always empty.

### 🌟 Enhancements

- **Artwork:** **Delete from the media server** deletes Plex's posters and backgrounds too, with Plex Media Server 1.43.0 or later.
- **Audit:** A result opens the title, season or collection it is about, with a click on its name.
- **Authentication:** A password hash pasted with its quotes or `APP_PASSWORD_HASH=`, as a container form keeps them, is refused with a message saying to remove them.
- **Install:** Overture can be installed from Unraid's Community Apps.
- **Media servers:** The log warns when a server's URL or key is set but `MEDIA_SERVERS` does not list it, and when a path map or collections folder is not mounted.
- **Operations:** An Assets run starts sooner, as it reads only the folders of the kinds of art or theme it covers.
- **Operations:** An Assets run's log says which source has nothing for a title, and why a saved selection is kept.
- **Operations:** The log line of a request that fails with a 5xx names the reason, such as which service did not answer.
- **OvertureDB:** A failed catalog or preset download says why, such as the HTTP status or the connection error.
- **Plex:** Sync asks Plex for less of each collection and label, and moves only the rows of Home that are out of place.
- **Radarr and Sonarr:** A failed request says whether the service refused it, such as a wrong API key, or could not be reached.
- **TMDB:** A failed request says whether TMDB rejected the token, refused the request or could not be reached.

### 🐛 Bug fixes

- **Artwork:** Matching art reports a media server that does not answer, instead of taking the server to have no image.
- **Artwork:** Black-and-white art that carries a colour profile shows in Chrome and Edge instead of as a broken image. Art already shown broken stays so until you delete `cache/thumbs/` in the config folder and clear the browser's cached images.
- **Artwork:** A link that cannot be saved is refused with the reason, such as what its host answered, instead of one message for every cause.
- **Artwork:** A link to a JPEG that starts with a lot of metadata, as Photoshop writes, is saved instead of refused.
- **Artwork:** A link to an image on a slow host is no longer refused after 5 seconds; the host gets 30, as it does for the download.
- **Artwork:** An image host that rate-limits Overture no longer empties the list of alternatives Plex offers; the images it holds are listed without their size.
- **Artwork:** Uploading an image of more than about 179 megapixels is refused with the reason, instead of failing with an internal server error.
- **Audit:** A media server that does not answer is reported as an error of its own, instead of as a missing image, and what the other servers hold is still compared.
- **Audit:** A title, season or collection that could not be compared at all is listed among the results with the reason, instead of only in the log.
- **Audit:** Fixing results that include a theme no media server holds a copy of fixes the others, instead of failing the whole fix.
- **Collections:** **Actor**, **Writer** and **Producer** criteria and sets find titles on Jellyfin and Emby. The next full sync reads every title's people once, so it takes longer than usual.
- **Collections:** A bulk change, a change to a group's collections and adding several presets name everything that failed and why, instead of only the last failure.
- **Collections:** A collection made from a TMDB person keeps its titles when TMDB has removed that person, instead of losing them.
- **Collections:** A collection that only adds titles syncs while one of its media servers is down, when the titles found meet its minimum without that server's.
- **Collections:** **Request missing** goes on with the other titles when TMDB cannot answer for one, and names it, instead of ending the whole request.
- **Collections:** A collection keeps its place when sorted by Home order, and its incorrect aspect ratio mark, after it is saved, instead of losing both until the page is reloaded.
- **Collections:** **When inactive** set on a collection's own page decides whether it leaves the media server outside its active dates. Until now only the group's and the global setting did.
- **Collections:** Every setting on the page of a collection its group's set makes is saved, such as its sync mode and minimum, instead of only how it is shown. A save refused because a sort title or summary gets too long changes nothing.
- **Collections:** A set that still names a removed library no longer counts it as a movie library when offering criteria and orders.
- **Collections:** A sort title template that names a group, such as `{group} {title}`, gives a collection without a group its title alone, instead of one led by a space that sorts it out of place.
- **Docker:** A media-server secret in `/run/secrets` that links to a file outside that folder is skipped with a warning, as the other secrets are.
- **Interface:** **Deselect all** clears every choice in Sync, Assets and Audit, collections ticked one by one and results a filter hides included.
- **Interface:** A show's seasons count episodes instead of files, and titles in result lists keep their place on a phone.
- **Interface:** **Check again** on a media server that does not answer says why the check failed, instead of doing nothing.
- **Interface:** Logs, counts and paths use JetBrains Mono on every device, instead of whichever monospace font it has, and labels in logs are centred.
- **Interface:** The installed app's icon has a background of its own, so it stays clear on a light home screen, launcher or taskbar instead of looking washed out. An app installed before may keep the old icon until the browser updates it.
- **Operations:** The progress of an Assets run follows its downloads, instead of showing as done while they are still running.
- **Operations:** An image of more than about 179 megapixels in a media folder no longer ends the whole Renamer scan.
- **Operations:** A local image that can no longer be read, though its size and date are unchanged, is read again and recorded as it is, instead of as unchanged.
- **Operations:** An unexpected error during a sync, a collection update or a schedule is logged with its traceback, instead of only its short message.
- **Operations:** An unexpected error on one title, collection or audited file is counted as that one's failure, instead of ending the whole run.
- **OvertureDB:** Saving Settings keeps the appearance chosen there when OvertureDB cannot be turned on or off.
- **OvertureDB:** An export's report names the titles it leaves out because OvertureDB would refuse them, such as one without an ID, instead of dropping them unmentioned.
- **OvertureDB:** A title or collection whose downloads cannot be queued after a sync is named in the log with the reason, instead of only being counted.
- **Sync:** A sync that finds the folder of a title added from TMDB queues the art and theme chosen for it, instead of stopping at that title and never finishing.
- **API:** The API description lists the 502 and 503 that routes asking TMDB, MDBList, Radarr, Sonarr or a notification service can answer.

## 0.7.0 - 2026-12-12

### 🚨 Breaking Changes

- **Collections:** **Audio codec** names DTS-HD Master Audio as DTS, as Plex's filter does, so **DCA-MA** is no longer offered: choose **DTS** in any collection that tests it, which otherwise matches nothing.
- **Storage:** Coming from 0.3 or earlier, start 0.4, 0.5 or 0.6 once before this release, so your uploads move to `uploads/`; this release leaves them in the old `images/` folder.
- **API:** Endpoints take their operation's name: `/api/asset-manager/` becomes `/api/renamer/`, `/api/server-audit/` becomes `/api/audit/`, and `/api/bulk/assets` becomes `/api/assets`. Live events follow: `match.*` becomes `assets.art.*`, `theme.*` `assets.themes.*`, `assets.scan.*` `renamer.*`, and `server.audit.*` `audit.*`. Job kinds `bulk_art`, `bulk_theme`, `asset_scan`, `server_audit` and `server_audit_fix` become `assets_art`, `assets_themes`, `renamer`, `audit` and `audit_fix`.
- **API:** Settings no longer take `radarr_root_folder` or `sonarr_root_folder`, and `/api/collections/arr-options` returns only `quality_profiles`: requests go to the root folder that holds their library's titles.

### 🚀 Features

- **Backups:** **Backups to keep** keeps the backups taken before the 3 most recent upgrades, the ones an older release can open, which daily backups otherwise pruned within days; set **Upgrades** to keep more or none.
- **Collections:** **Add collections** on a group's page moves any number of collections from other groups into it at once, picked from a filterable list.
- **Collections:** **Request missing** adds each title to the root folder where Radarr or Sonarr already keep most of its library's titles, so libraries in different root folders each get their own; the root folder settings are gone.
- **Interface:** With **Disable fetching art from media server** on, a title's art tab offers **Load from media servers**, for a title TMDB has too few images for, without changing the setting.
- **Interface:** Dropping an image file anywhere on an art tab uploads it, and dropping a link or an image dragged from another page saves it, as pasting does.
- **Operations:** **Delete** in Renamer deletes the images and theme MP3s you tick, after asking, such as a `folder.jpg` that cannot be renamed because a `poster.jpg` is beside it.
- **Themes:** `YOUTUBE_COOKIES_FILE` signs theme downloads and YouTube search in to YouTube with cookies exported from your browser, for when YouTube asks to confirm you are not a bot. Overture reads a copy and never changes your file.

### 🐛 Bug fixes

- **Assets:** Art or a theme saved while Radarr or Sonarr removes the title's folder fails, instead of making the folder again holding only that file.
- **Assets:** Saving art in one image format never deletes a file in the slot's other format that is not an image, such as a `poster.png` holding something else; the save stops and names the file.
- **Assets:** An Assets run no longer replaces a selection you save while it compares that art with a source, or a collection's generated art missing from a server, which the next sync draws and sends.
- **Assets:** A failed source beside one whose art was below the match threshold is reported as an error, and the title is tried again on the next run instead of counted as checked.
- **Assets:** Deleting a title's art or theme from Jellyfin or Emby, which deletes its file in the media folder too, records the file gone instead of showing it until the next scan.
- **Assets:** Asset runs, folder scans and audits work on a selection of more than 32,766 titles, which failed before doing anything.
- **Assets:** A skip count is saved as a whole number, and a title's art panel says no art sources were found only once the search has finished without error.
- **Authentication:** With `AUTH_MODE=none`, a request that still sends an API key, such as one deleted since, is let through like any other instead of refused.
- **Backups:** Starting Overture removes the SQLite journal a backup cut off by a crash left in the backup folder.
- **Backups:** The backup schedule stays editable after a failed refresh, and its next run is shown only for the schedule as saved.
- **Collections:** Deleting a collection's art from the servers leaves its Plex copy recorded as showing it, since Plex cannot delete artwork, instead of sending it again on the next sync.
- **Collections:** When one server fails while collection art is saved or deleted, what the other servers already did is recorded, so the next sync finishes the rest.
- **Collections:** A Radarr or Sonarr behind a proxy that answers with a sign-in page is reported as that server's error, instead of an internal server error.
- **Collections:** A collection theme written to a Jellyfin collection's folder is recorded even when Jellyfin then fails to refresh, instead of failing the download.
- **Collections:** A Plex smart collection that tests an audio or subtitle language, a codec or **Audio channels** holds every title with it, such as DTS, 5.1 or Norwegian, instead of few or none where Plex names the value its own way.
- **Collections:** **Audio channels** on Plex holds the layout Plex recorded for a track, as Plex's own filter does, instead of one guessed from its channel count: a 6-channel track Plex gives no layout is no longer 5.1.
- **Collections:** A Plex smart collection that tests **Bitrate (Mbps)** compares it in the unit Plex filters by, instead of taking every movie for above the value.
- **Collections:** A Plex smart collection of shows that are not Dolby Vision, HDR10+ or Dolby Atmos leaves out shows with some episodes that are.
- **Collections:** Plex smart collections of shows no longer offer **HDR** or **In progress** with **is not**, which Plex tests on any one episode; the editor suggests a regular collection for them.
- **Collections:** A Plex smart collection that tests **Collection** no longer tests another collection whose Plex number equals the chosen collection's ID.
- **Collections:** Syncing one server's libraries keeps the titles a managed collection holds on your other servers.
- **Collections:** Removing a library from a collection on Jellyfin or Emby keeps the collection there for its other libraries, instead of deleting it until the next sync made it again.
- **Collections:** An unmanaged collection you adopt while a new collection's first sync waits to take it over stays yours, instead of being deleted.
- **Collections:** A collection taken off the servers keeps its copy on a server that is not configured right now, so that server's collection is managed again when it returns.
- **Collections:** Renaming a collection to a title another collection in one of its libraries has is refused, as creating one is, instead of the two becoming one collection on the server.
- **Collections:** **Assign group** leaves a group's separator and the collections its set made in their group, and a separator can no longer be orphaned; either left a collection no one could manage.
- **Collections:** A number in criteria, such as a year, can be cleared and typed again, instead of turning into 0 as you clear it.
- **Collections:** A set's preview shows only while it matches the set as you have it, instead of the collections an earlier version of the set would make.
- **Collections:** A new collection's chosen preset stays shown in **Presets** when the presets reload, instead of the choice clearing while the form keeps it.
- **Collections:** A collection's **Active from** says that blank dates take its group's, and a failed creation is retried with **Save** or **Save and Sync**, which check the form and keep your choice to sync.
- **Collections:** Removing a group's set lets the collections it had deselected sync again as ordinary collections.
- **Collections:** Deleting a group that Overture refuses keeps the group's separator.
- **Collections:** Criteria on when a title was last played work for titles never played when Overture runs west of UTC.
- **Downloads:** Cancelling a download just as it starts saving cancels it, instead of writing the new file to the media folder without recording it.
- **Downloads:** The daily clean-up of the image cache no longer deletes an old cached image a download is about to use, which failed the download.
- **Emby:** Movies get their resolution and production countries, so resolution and country criteria match them.
- **Emby:** Replacing a title's background removes the backdrops Emby downloaded, so Emby shows the new one, as Jellyfin does.
- **Interface:** Thumbnails, uploads and art you choose by hand go ahead of the image work and downloads a running sync or Assets run has queued, instead of waiting minutes behind it, which made saving art hang and uploads seem to fail.
- **Interface:** Collection and group pages keep **Save** in view at the bottom left while you scroll, where notifications do not cover it on a computer.
- **Interface:** On a phone, art and theme tabs show their status colour instead of a red cross, and tapping the open tab's status icon asks what to remove; tapped buttons, tabs, cards and rows no longer stay highlighted as if hovered.
- **Interface:** A run's log survives a brief loss of the live connection, and downloads that finished meanwhile refresh their titles, instead of the log emptying.
- **Interface:** While the live connection is unavailable, Overture refreshes its data only when the server reports a change, instead of downloading the whole library every 5 seconds.
- **Interface:** Saving a show's art no longer reports **Save failed** when only reading its seasons for auto-advance fails; the art is saved and the view stays.
- **Interface:** Toggling monitored keeps changes that arrived meanwhile, such as a finished download's art status, instead of showing the title as it was before.
- **Interface:** Two section links clicked in quick succession leave the page on the second section, instead of scrolling between both.
- **Interface:** A single-slot match names the image its identical candidates match, such as the media server's, and durations just under a minute or a second show in the next unit.
- **Interface:** Findings you unchecked in a running audit or Renamer scan stay unchecked when the run ends, instead of being checked again before you fix them.
- **Interface:** A collection's download is announced only in the browser that started it, and a download that finishes before its request returns is announced instead of shown as queued until the page reloads.
- **Interface:** The OvertureDB switch in Settings stays as you set it when the status refreshes before **Save**, and saving says when turning it on or off failed.
- **Interface:** Opening a collection keeps the sidebar on a group or TMDB search that reads as a number, such as `2024` or `007`.
- **Interface:** Statistics no longer blames a media server for collections when no configured server has any.
- **Interface:** Reloading the page several times in a row no longer leaves posters loading for many seconds: the library list is built once and shared until something in the library changes.
- **Interface:** A season without a poster of its own offers no **Clear** because another season has one, and a title's tabs open while only its summary has loaded.
- **Interface:** Changing the sidebar search after a TMDB search clears the TMDB results it showed, and the sidebar keeps its scroll position when you return to a list.
- **Interface:** Escape in a colour field closes only the colour picker, ArrowUp in a searchable list starts from its last option, and popup tabs move with the arrow keys, Home and End.
- **Interface:** Sources in a source order move with ArrowUp and ArrowDown on their handle, and a person criterion keeps at least one credit role.
- **Interface:** Deleting a custom filter asks first, and an earlier save or delete error clears when you try again.
- **Jellyfin:** A show Jellyfin or Emby lists with two seasons under one number, such as an empty one beside the one holding the episodes, syncs instead of failing with `UNIQUE constraint failed: seasons.media_item_id, seasons.season_num`.
- **Jellyfin:** Specials and future seasons holding only episodes Jellyfin or Emby lists as missing or unaired are left out of Overture, instead of counting as seasons that need a poster; run a full **Sync** after upgrading.
- **Jellyfin:** A background replaced on Jellyfin or Emby shows in Overture instead of the browser's cached old one.
- **Library:** Deleting several titles at once waits for a download saving to one of them, instead of the download failing or leaving its file unrecorded.
- **Logs:** A request your browser cancels before Overture answers, such as an image it no longer needs, is logged as the client leaving instead of as a server error with a traceback.
- **Media servers:** A page read right after a change on a media server, such as a new poster, shows the change, instead of what a read started before it found.
- **Operations:** Renamer renames only image and MP3 files, and never over a file already there.
- **Operations:** A title or collection the media server fails to answer for, such as one deleted there since the last sync, is reported as an error and the audit goes on, instead of the whole audit failing.
- **Operations:** A sync schedule saved with every library selected covers libraries added later, instead of only the libraries there when it was saved.
- **Operations:** A schedule's switch goes back when turning it on or off fails, **Run** is unavailable while the schedule runs, and editing a schedule deleted elsewhere saves it as new.
- **Operations:** **Select all** in the audit selects only findings Overture can fix, such as leaving out rows already refreshed or with no media server.
- **Operations:** A long audit or Renamer result fits the popup, which no longer scrolls into empty space below the log.
- **Operations:** A finding's outcome, such as **Deleted** or **Not fixed**, stays inside its row, and badges too wide for a phone are cut at the row's edge.
- **Operations:** Renaming or deleting Renamer findings, or fixing audit findings, no longer announces again that the scan or audit finished.
- **Operations:** A run's time counts on steadily while the server is busy, instead of jumping ahead or stopping until the run ends.
- **OvertureDB:** Saving or discarding a collection's draft keeps the poster style the list shows, and discarding drafts that fails partway shows the drafts already discarded as gone.
- **OvertureDB:** A title whose server gives it another title's IMDb or TVDB ID no longer takes that title's OvertureDB art, theme or no-theme flag; the library still flags its IDs as mismatching, but no longer counts the title complete in OvertureDB or opens that entry from it, and the catalog view no longer links that entry to it.
- **OvertureDB:** A title OvertureDB says has no theme gets no ThemerrDB theme from incremental syncs when **Trust OvertureDB's No theme flag** is on, as Assets runs already did.
- **OvertureDB:** A title or collection matched again while a sync queued its downloads no longer gets the art or theme picked for its old match.
- **OvertureDB:** Discarding the exported drafts after an export keeps the drafts it left out and those changed since it started, instead of discarding every draft.
- **OvertureDB:** Exporting selections reports a draft that no longer passes the catalog's rules and exports the library's selections for that title, instead of leaving both out silently.
- **OvertureDB:** The contribution link for a show with many season posters opens on GitHub, leaving the season posters to add, instead of being too long to open.
- **OvertureDB:** A failed catalog sync reports no collections imported.
- **OvertureDB:** Discarding drafts discards the drafts listed when you confirmed, and an entry's paste waits while its draft saves.
- **Search:** Searching TMDB for a number written in other digits, such as `²`, finds nothing instead of failing.
- **Security:** A movie kept directly in a library at the top of a filesystem, such as `/movies/Film.mkv`, no longer lets Renamer scans and audits open every folder on the host; only that library is trusted.
- **Security:** An artwork address whose host answers with an internal address only when Overture connects is refused, as one that resolves to it when checked is.
- **Security:** With `AUTH_MODE=none`, Overture refuses changes a browser sends from another site's page, so a page you visit elsewhere cannot use your open instance. Scripts are not affected.
- **Security:** yt-dlp, ffmpeg and the other programs Overture runs get only the environment they need, never its API keys, OIDC secret or password hash.
- **Statistics:** Totals and coverage count only the titles and seasons the library lists, leaving out titles the servers removed and seasons without files in a show's folder.
- **Sync:** A full sync goes on when one media server stops answering partway through: that server's titles and collections stay as they were, and the other servers sync.
- **Sync:** A title matched again on your first media server, such as with Plex's **Fix Match** or Jellyfin's **Identify**, takes that server's new TMDB, TVDB and IMDb IDs, and its TMDB facts are read again; it kept the IDs of its old match.
- **Sync:** An incremental poll finds media added just as the previous poll started, which Plex stamps to the whole second, or on a server whose clock runs a little behind Overture's.
- **Sync:** A library sync no longer fails when a server lists a library under its former type again, such as a library made a movie library again after it held shows.
- **Sync:** Titles whose library was removed are hidden even when the server reuses the library's key for a library of the other type.
- **Themes:** Theme downloads use yt-dlp 2026.12.6, which asks YouTube for its `tv` player by default instead of `main`, as setting `player_js_variant` to `tv` by hand did, and for the newer `tcl` player where `tv` does not fit.
- **Themes:** A failed theme download names the error yt-dlp or ffmpeg reported, which their other output could push out.
- **Themes:** YouTube search in Assets runs takes the first of the top 10 results within the theme duration limits, instead of failing when the top result is too long or short.
- **Themes:** Theme downloads work when the config folder's name holds `%` sequences yt-dlp reads as its own.

## 0.6.0 - 2026-12-05

### 🚨 Breaking Changes

- **API:** `GET /api/library/items` returns compact `MediaItemSummary` items (with `has_folder` and `library_ids` in place of `folder_path`, `copies`, `deliveries` and candidate detail) so large libraries load quickly; fetch `GET /api/items/{id}` for full item detail, which carries `has_folder` and `library_ids` too. A movie's `season_posters_status` is `null`, and `/api/ready` reports `image_workers` in place of `phash`.
- **API:** collection groups are one resource: `GET /api/collection-groups` lists each group with its set, and `GET`, `PUT`, `PATCH` and `DELETE /api/collection-groups/{name}` read, save, rename and delete one. `/api/collections/group-policy` and `GET /api/collections/sets` are gone, and the group's name moves from the query to the path.
- **API:** A custom set value's `criteria` maps each media type to its criteria, and the value makes collections only of the media types it names. Schedule, backup schedule and OvertureDB status responses drop `timezone`; the realtime snapshot's `timezone` names the zone cron expressions are read in. Every time the API and WebSocket send is UTC (`…Z`), including `next_run`, which carried `TZ`'s offset, and the backup list's `created_at`.
- **API:** `PUT /api/collections/{id}` saves a collection's criteria with its options, in `rule`, which a set's collection leaves out; `PUT /api/collections/{id}/rule` is gone.
- **API:** the OpenAPI schema declares the session cookie and the API key as the `Session` and `ApiKey` security schemes, which every operation that needs signing in names, instead of listing them as a cookie and a header parameter on each; a client generated from the schema sends the key through its authentication option.
- **Backups:** a backup taken before a database upgrade is named after the version the copy is at, as `overture_<time>_at_<version>.db`. Backups named `overture_<time>_before_<version>.db` hold the same thing but are no longer listed, kept by retention or removed; rename `_before_` to `_at_` to keep managing one, or delete it.
- **Collections:** Every collection Overture manages names a group, chosen or typed when you create, adopt or assign it; there is no reserved **Ungrouped** group. An existing Ungrouped group stays as an ordinary group of that name, which you can rename, delete or make a set. The API refuses a collection, adoption or Assign group without a group, and deleting a group that holds collections needs `move`, `orphan` or `both`; `keep` is gone.
- **Configuration:** `PHASH_WORKERS` is renamed `IMAGE_WORKERS`, as its processes now also render thumbnails and generated art; rename it in your `.env` or compose file, or the default of `1` applies.
- **Interface:** A group's page is `/collections/groups/<name>` alone, and the group the sidebar lists elsewhere is `?group=<name>`, replacing `?collection_group=group:<name>`; links saved with the old parameter open the sidebar at the top.

### 🚀 Features

- **Collections:** stream metadata (audio and subtitle languages, audio, video and subtitle codecs, audio layout, HDR, Dolby Vision, HDR10+ and Dolby Atmos, plus movie file size and bitrate) syncs from Plex, Jellyfin and Emby and works in regular collections; OvertureDB's codec, channel and language presets now create regular collections everywhere.
- **Collections:** Clicking a group opens its own page, laid out as a collection's: its name, its set, its collections, settings and active dates, with **Export** and **Delete group**. It replaces the **Collection groups** popup; type a new name in a collection's **Group** to make a group.
- **Collections:** **Presets**, first in a new collection's Setup, fills the form from one of OvertureDB's ready-made collections or sets, such as Holidays, Decades, Franchises and TMDB charts, grouped by category, in every library of its media type on every server; change anything before saving. A preset says what its collections are, such as their criteria, titles, order and active dates; how they are shown, their art and themes follow your defaults, such as **Automatic art**.
- **Collections:** A collection or set saved from a preset remembers it: when OvertureDB changes the preset, its **Setup** says what changed, and **Take changes** applies only those parts, keeping everything you changed, while **Keep mine** leaves it as it is.
- **Collections:** Saving a set makes its collections in Overture at once, as saving a collection does; a sync puts them on the server.
- **Collections:** **Set: <group>** beside a set's collection opens its group's page.
- **Collections:** Choosing several in **Presets** adds them all at once with **Add**, each as choosing it alone and saving would.
- **Collections:** **Export**, on a group's or a collection's page and among the collection operations for everything the filters match, saves them as a file another install loads beside **Presets**. It holds only what you set, without the settings each collection inherits.
- **Collections:** The GitHub badge on a group's page and a collection's **Configure** tab opens OvertureDB's preset form filled in with its title and exported file, and names the preset it was saved from.
- **Collections:** A custom set's collection has criteria per media type, so a universe can name its movies by TMDB franchise and its shows by TMDB ID, and makes collections only of the media types it is ticked for.
- **Collections:** With several media servers, an item's and a collection's badges, shown with each server's Plex, Jellyfin or Emby logo, link to their page on each server; the poster still opens it on the first.
- **Interface:** Choosing a saved **Custom filter** shows its conditions at once, ready to change and save.
- **OvertureDB:** Presets are smart wherever Plex tests all they select by itself, such as Decades, Genres and Studios. Universes adds shows and twelve more universes, such as Arrowverse, Batman, Spider-Man and Godzilla, and Rocky / Creed now holds the Creed films; the new Show Franchises preset gathers shows with their spin-offs, such as NCIS and Doctor Who; TMDB charts adds Now Playing, Upcoming, Airing Today and On the Air; US TV ratings adds TV-Y7.
- **Packaging:** native Linux releases add `arm64` archives (`overture-<version>-linux-arm64.tar.gz`) tested on Ubuntu and Debian alongside `x86_64`.

### 🌟 Enhancements

- **Collections:** **Save** on a collection sends its criteria and settings in one request, so they are saved together.
- **Docker:** `yt-dlp` and Deno caches persist under `/config/cache` instead of temporary `/tmp` storage.
- **Interface:** Reloading shows your library, collections and settings at once from a copy the browser keeps, while Overture refreshes them; signing out removes the copy.
- **Interface:** Resting the pointer on a sidebar row fetches its page, images and the art or theme candidates it opens on, so it opens complete, and the library is no longer downloaded again every minute while live updates keep it current.
- **Interface:** Auto-advance fetches the next title's details and the candidates of the slot it opens on ahead, as well as its images, so moving on never waits.
- **Interface:** Pages and popups no longer show "Loading …" lines that push the page down while data arrives; only a failed load shows a message, with **Retry**.
- **Interface:** The top-right menu opens and closes on click rather than hovering, and popups load separately from the initial page so Overture opens with less JavaScript upfront.
- **Library:** library listing chunks large libraries into bounded database batches and compresses API responses with gzip.
- **Library:** The library list builds about five times as fast with a fraction of the memory, from the stored titles directly: about 1.3 s instead of 5–7 s for 10,000 titles.
- **Logs:** Durations read as the pages write them, such as `2m 3s` or `250ms`.
- **OvertureDB:** catalog downloads target `/v<schema_version>/` on GitHub Pages so schema updates never break older Overture releases.
- **OvertureDB:** Catalog and preset downloads verify OvertureDB's `SHA256SUMS`, and scheduled catalog syncs skip re-importing a catalog this version of Overture already imported.
- **Performance:** Overture shows the movies as soon as they load, without waiting for the shows or OvertureDB's status, and saving a collection refreshes only the collection lists and the links it changes.
- **Performance:** Thumbnails and generated art are drawn in the image worker processes, which are replaced as they age.
- **Sync:** The log notes TMDB's progress once per hundred titles rather than for every four.

### 🐛 Bug fixes

- **Authentication:** Signing in with OIDC from a `/collections` or `/overturedb` link returns to that page instead of failing validation.
- **Collections:** A group cannot be named `.` or `..`, which a link to its page would lose.
- **Collections:** Plex separators sync without a 404 error: Plex's library edits reach only collections that hold items, so an empty separator is edited directly and has no Home row to set.
- **Collections:** The Franchises set makes a collection for every franchise a universe holds, such as Star Wars Universe beside each Star Wars franchise; a collection gathering several TMDB franchises is none of them, and no longer takes the lowest-numbered one's art, theme and server collection.
- **Collections:** A sync writes a managed collection's sort title and summary on every server alike: a value is locked, and none hands the field back to the server unlocked, instead of leaving a sort title Overture no longer sets locked at its old value. Jellyfin and Emby no longer lock an empty summary.
- **Collections:** A collection's or group's page opens with only Setup and Content expanded every time, including a group's Members.
- **Collections:** Reading a group's defaults with Automatic art or OvertureDB poster styles set no longer logs a Pydantic serializer warning.
- **Collections:** A separator no longer prepends its group to sort titles unseen: its collections sort by the group's **Sort title**, which shows `{group} {title}` for groups that relied on the hidden default. Turning **Separator** on for a group whose sort titles do not start with its name sets that **Sort title**, so the separator has its collections to head; a group whose collections sort by their own names, for Plex's letter bar, has none.
- **Collections:** Saving an append collection's title or settings no longer brings back, at its next sync, members removed from it on the server; only members chosen in Overture replace the server's.
- **Collections:** Clicking **Smart** or **Regular** in **Collection type** switches the kind, as the switch does; a set's collection shows the kind its set decides.
- **Collections:** **Stop the set...** on a group's page asks first, then keeps the set's collections as ordinary members of the group, instead of the set returning on the next refresh.
- **Collections:** A TMDB franchise collection lists the films TMDB has not dated yet after the released ones, instead of first.
- **Collections:** Date conditions compare dates on the server's `TZ` clock, as Plex does, so a title added just after midnight counts for that day rather than the day before in UTC.
- **Docker:** Every image build applies Debian's latest security updates, instead of reusing an earlier build's.
- **Interface:** Times show on your browser's clock, such as Statistics' **Updated**, instead of UTC where a page left the zone out; cron fields name the server's `TZ` they run in.
- **Interface:** Clear buttons on tabs show their cross icon on keyboard focus and appear on touch screens only on the active tab, and **Art** category tabs stay reachable by keyboard from **Themes** and **Configure**.
- **Interface:** The TVDB badge shows its whole logo in light mode, where the white `db` disappeared against the badge.
- **Library:** Removing a title's art or theme from both its folder and the server deletes Overture's file first, so Jellyfin and Emby no longer fail with a 502 when they may only read the media folder.
- **Logs:** A failed Plex request logs its path, hiding only the plex.direct address.
- **Media servers:** An error from a media server says what the server answered, such as Jellyfin's reason for refusing a request, instead of the HTTP status alone.
- **Themes:** An Assets run tries a theme that failed to download before again, as a manual download does, instead of passing it over until it succeeded once.

## 0.5.0 - 2026-11-24

### 🚨 Breaking Changes

- **API:** titles and collections carry their poster, background and theme under `assets`, and seasons their poster under `poster`: each with its selection, the content Overture holds, its status and where it is delivered, per server and folder. This replaces the flat `poster_*`, `background_*`, `theme_*` and `youtube_*` fields; existing choices and files are converted.
- **API:** setting or removing a collection theme returns the theme, and job events carry `log_targets` in place of their outcome counters.
- **API:** WebSocket events carry every field, `null` where it has no value, instead of leaving it out.
- **API:** an asset says whether it is `selected`, `GET /api/collections/{id}/theme` returns the theme as an asset, and Server audit fixes take a collection's theme by `collection_id`.
- **API:** a missing TMDB, Radarr, Sonarr or MDBList setting is answered with 409, as a missing media server is, instead of 503 or 400; season artwork asked of a title without a season, and clearing a kind of result that cannot be cleared, are answered with 422.
- **API:** IDs in paths and bodies are at most 9007199254740991, the largest a JSON client reads exactly.
- **API:** the `collection.theme.updated` event is removed; `collection.updated` reports a theme change.
- **Library:** Overture shows a title's or season's poster and background from the media server only once a full **Sync** has read which images the server shows; run one after upgrading.
- **Operations:** **Replace existing** is gone from Assets; each art and theme source list holds **Current selection** instead, which you drag to decide which sources may replace what a slot already holds: those above it replace, those below only fill empty slots. Saved schedules keep what they did: Current selection first where Replace existing was off, last where it was on. In the API, `overwrite_existing` is removed and `source_order` must include `current_selection`.

### 🔒 Security

- **API:** a request body larger than 1 MiB, or 20 MB for an image upload, is refused with 413 before it is read, so no request, signed in or not, can fill Overture's memory.

### 🚀 Features

- **API:** criteria fields say whether they match values ignoring case (`ignores_case`), and routes that need signing in document their 401 and 403 answers.
- **API:** `GET /api/collections/field-values` without a `library_id` lists the values of every library of the media type; titles and seasons name the version of the image their lead server shows (`server_poster_version`, `server_background_version`); job events count what a run has `read` while it plans; and a collection's `order_type` may be `null` to inherit.
- **API:** the schema documents every answer a route can give: 404 for a path that names nothing, 400 for a body that is not text, 409, 502 and 503 from a route that needs a media server, and a 422 that either lists each issue or says which rule was broken.
- **Collections:** **Resolution** criteria test shows on every server: a show holds each resolution its episodes come in, and a movie each of its versions', so **Resolution is 4K** matches as Plex's smart collections do. Shows gain theirs at the next full **Sync**.
- **Collections:** **Set sort** in Collection operations can return the filtered collections to **Inherit group or global default**, as **Set visibility** can.
- **Collections:** each library's criteria are headed by its server's badge and edged in its colour when several servers are configured.
- **Interface:** hovering a title's or collection's **Poster** or **Background** tab names the servers, or the folder, that do not yet show Overture's image.
- **Interface:** every list of libraries, art sources, theme sources and metadata issues offers **Select all** and **Deselect all** beside the list's name, partly ticked while only some are chosen.
- **Interface:** show filters take in season posters: **Season posters complete**, season posters in **Art resolution** and **Art source**, and season poster source and width in custom filters; **Art resolution** also offers **Any art**.
- **Operations:** Sync, Assets, Renamer and Server audit count what they have read while they plan, instead of showing **Planning...** until the total is known.

### 🌟 Enhancements

- **Artwork:** TMDB and OvertureDB each list every candidate they offer; media servers and collection members leave out images already in TMDB, OvertureDB or an earlier server.
- **Collections:** a sync checks the art and theme of every server copy, not just the first, and a collection is complete only once every copy shows them.
- **Collections:** a chosen theme stays chosen when a server plays another; the collection's next sync or an Assets run sends it again.
- **Interface:** dropdowns and menus share one floating list; typing a letter in a dropdown jumps to the choices it starts, and comboboxes narrow their values as you type.
- **Interface:** opening a collection from the sidebar shows its poster, background and art candidates at once while its full details load, and auto-advance preloads the next collection's images.
- **Interface:** saving a collection reads the library's titles again only when its members or TMDB collection change, so editing collections one after another stays quick instead of slowing every page.
- **Interface:** sidebar rows sit square against each other, and Renamer and Server audit results are spaced without a dark band cutting into the flagged rows' edge.
- **Interface:** a criteria value is typed, with the values the libraries hold listed as you type, however many there are, such as every actor; a collection is picked by its title from the same list.
- **Interface:** an image larger than 20 MB is refused before it uploads, saying so.
- **Interface:** a database record names an asset's copy by its server and file, such as `Background on Jellyfin`, and other rows by what they are, such as `Collection rule 19`.
- **Library:** auto-unmonitor counts a title's theme as complete when OvertureDB says it has none and Overture trusts that flag.
- **Operations:** a greyed-out button to start a run says why beside it and when hovered, such as nothing chosen yet or another operation running; **Rename** and **Refresh** say to select something first.
- **Operations:** Server audit compares and fixes collection images and themes exactly as a sync does, and records what it finds on a collection's copies, so the collection's status follows the audit.
- **Operations:** Assets runs decide titles and collections by the same rules: a saved choice is restored wherever a place lacks it, a source replaces a different image or theme only when ranked above **Current selection**, and planning lines count `assets` and `collection assets`.
- **Operations:** a sync logs each collection on each server, in each library: created, how many titles were added and removed, unchanged, deleted and why (such as a library leaving it), or left alone and why, so a run's totals count collections too. Reading the servers logs how many collections each lists, each new one and each one gone.
- **Renovate:** Overture and OvertureDB share one preset, so a dependency both use updates alike in each.
- **Statistics:** the images Overture uploads to collections count in the image cache, not in the artwork sizes.

### 🐛 Bug fixes

- **API:** a list's limit, such as 1,000 collections for a sync, counts every ID sent, so a list padded with repeats is refused as the schema says.
- **API:** a refused method's answer names the allowed ones in `Allow`.
- **API:** an ID too large for the database is refused with 422 instead of failing with 500.
- **Collections:** the bulk sort title template takes as many characters as the sort title format.
- **Collections:** Emby makes new collections again instead of failing with HTTP 500, and Jellyfin and Emby collections of more than about 200 titles sync instead of failing with HTTP 414.
- **Collections:** renaming a Plex collection renames the collection tag its titles carry too, clearing any orphaned tag left by an earlier deletion instead of failing with HTTP 409, so deleting it later no longer makes Plex create it again under its old title.
- **Collections:** uploading a collection background to Jellyfin or Emby replaces its primary backdrop instead of adding behind an existing one.
- **Collections:** a sync never locks the titles in a Jellyfin or Emby collection. Jellyfin and Emby keep a collection's name, and its summary when Overture sets one, through metadata refreshes, by locking those fields alone, so the server no longer renames it after the TMDB collection its name resembles (such as `Foreign` becoming `The Foreign Exchange Student Collection`).
- **Collections:** a collection a server made while failing the request is found by its title at the next sync instead of made again, and a server collection belongs to one Overture collection only, even when Jellyfin gives one made again the ID of one it deleted.
- **Collections:** one server refusing a collection no longer stops the others: its error is logged for that server, the others sync, and a collection made on another server before the refusal is kept instead of made again by every sync. A timed-out membership or details write to Jellyfin or Emby is retried.
- **Collections:** adopting a collection of more than 1,000 titles works; it failed with an internal server error.
- **Collections:** a sync keeps the art Overture uploaded while the server still shows it. Plex changes a collection's image link whenever the collection is edited, which a sync took for a replaced image, so collections lost their complete art and the next Assets run uploaded it again.
- **Interface:** removing one season's poster from a title's record works; it was always refused.
- **Interface:** an OvertureDB entry's art panel stays usable after a choice it cannot save, such as an upload.
- **Interface:** a collection offers to remove its theme only when it has one.
- **Library:** opening a show's season, stepping between seasons and going back to them no longer fails with "Something went wrong".
- **Library:** titles and seasons without a poster or background on the media server no longer ask the server for one, which filled the log with `provider-art -> 502` errors; one the server no longer has is answered with 404.
- **Library:** custom filter conditions offer the values of every library they test, so Collection and other lists are no longer empty when the first library holds none.
- **Operations:** an Assets run that may replace a saved choice downloads it again when its file is missing and no source finds anything, instead of leaving the slot empty.
- **Operations:** a run's log offers its media server filters when it is about more than one server; the log covered them.
- **Operations:** a run's log shows every line it has counted, even while the run is quiet, instead of empty placeholder rows when opened or reconnected mid-run.
- **Operations:** a running collection download shows its stage instead of `undefined/undefined`.
- **Operations:** Server audit no longer reports a collection out of its active dates as having no server copy; its sync took it off the servers on purpose.
- **Operations:** a run's log filters and its notifications count the targets each line names, so `94 collections` counts 94, as the run's totals do.
- **Operations:** log lines name a collection's asset as one, such as `Alien (collection poster)`, so it never reads as the title of the same name; theme lines name the theme.
- **Operations:** a title or collection that leaves the library during an Assets run is skipped, not an error, in every kind of run.
- **Settings:** the global sort title and summary formats take as many characters as a group's or collection's.
- **Sync:** a season the media server could not number, such as Jellyfin's "Season Unknown", is left out instead of being taken for Specials, so a show holding both syncs instead of failing with `UNIQUE constraint failed: seasons.media_item_id, seasons.season_num`.
- **Themes:** searching by YouTube link or video ID finds the video; the IDs were always refused. A link whose ID is longer than 11 characters names no video, instead of the first 11 characters of it.
- **Themes:** a title with `$` in it, such as "Ca$$h", is searched for as it is written.

### 📚 Documentation

- **Docs:** a Media server settings page lists the library, metadata, collection and theme music settings each server needs, and installation warns to apply them first.

## 0.4.0 - 2026-11-20

### 🚀 Features

- **API:** library items and collections list their `metadata_issues`; `/api/library/filters` lists, matches and saves custom filters.
- **Collections:** **Theme** (global, per group or per collection) can be **Not needed**: the theme counts as complete without one and none is chosen automatically.
- **Collections:** **Generated poster group** (global, per group or per collection) chooses whether generated posters show the collection's group above its title.
- **Collections:** the **Background** tab also offers the members' TMDB backgrounds, up to 10 each and 100 in all, fetched when the tab opens.
- **Collections:** Plex smart collections test **Subtitle codec**, **File size (GB)** and **Bitrate (Mbps)**, for shows also **Episode added** and **Episode last played**, and order shows by **Latest episode added** and **Unplayed episodes**.
- **Interface:** **Custom filter** in the movie and show filters saves named filters that test any metadata collection criteria test, TMDB and MDBList sources, and each title's library status (art, theme and OvertureDB status, sources, widths, metadata issues), in nested groups. **Add saved filter...** adds one to any criteria.
- **Interface:** the sidebar's TMDB search also finds the titles of a person, company, keyword or public list, by name, TMDB ID or link.
- **Media servers:** several Plex, Jellyfin and Emby servers at once, named in `MEDIA_SERVERS` and configured with `MEDIA_SERVER_<NAME>_*` variables. Titles are shared across servers, files are written under every name their servers read, collections span libraries on any server (a smart collection is smart in its Plex libraries and regular elsewhere), and `PATH_MAP` maps folders a server sees elsewhere.
- **Operations:** job logs and Server audit results can be filtered by media server; lines and filters name the server and are coloured by its kind.
- **Operations:** Assets can run **Specific collections**, beside groups and libraries, now or on a schedule.
- **OvertureDB:** the catalog view shows your library's file when the linked title or collection has the same art chosen, instead of fetching it.

### 🌟 Enhancements

- **API:** library IDs name their server (`1:2`); titles and collections list their `copies` per server instead of one `server_item_id`; settings list `media_servers`; capabilities, server links and server audit results are per server.
- **API:** collection field values carry a `label` and fields a `by_id` flag; job log lines carry `server_id`, `log_servers` is keyed by server number and `hide_server` takes numbers; download events name collection art and themes as one `collection` target.
- **Art:** perceptual hashes compare 256 points instead of 64, so another scan or grade of a poster no longer matches at distance 0. Existing fingerprints are taken again: a title's on its next refresh, a collection's from the image Overture keeps.
- **Backups:** a backup taken before a database upgrade is named after the version it was taken of (`overture_<time>_before_<version>.db`), and retrying the same upgrade replaces it rather than adding a copy.
- **Collections:** a **Collection** condition names the collection by ID, so it keeps matching after a rename, in Plex smart collections too. Saved criteria, saved filters and sets are converted; a title several collections shared becomes a group testing each.
- **Collections:** **Automatic art** and **OvertureDB posters** are ordered lists you tick and drag: Automatic art tries OvertureDB, TMDB and Generate in your order, and a collection takes the first OvertureDB poster style available. Saved choices keep what they did. **Contribute to OvertureDB as** starts from the first style ticked.
- **Collections:** generated posters are 2000×3000 with dithered gradients; collections get them again on their next sync.
- **Collections:** a smart collection tests a show's **Network** as TMDB names it, as a regular one does.
- **Collections:** **In the last** and **not in the last** count back from the moment they are tested, as Plex does.
- **Collections:** the **Missing** section is shown only for collections whose criteria use TMDB or MDBList lists, and **Automatic theme** stays visible, switched off, while **Theme** is **Not needed**.
- **Interface:** library lists are grouped under their media server; messages name the field, media type and server they are about; the database record leaves out jobs and names each server copy.
- **Interface:** saved filters are shared between movies and shows wherever their conditions apply; same-named filters that agree become one.
- **Interface:** criteria list a field's fixed values and those your library holds; IDs, TMDB keywords and labels stay typed.
- **Interface:** the filters popup is wider with **Custom filter** under Libraries; **Auto-match art on load** and **Auto-search themes on load** moved to Workflow in Settings.
- **Interface:** a page or popup that fails to draw shows the error with **Try again**, and an item's link to its OvertureDB collection uses the collection icon.
- **Operations:** an Assets run queues collection art in the art download lane, so its log shows it **Queued** and then **Downloaded**; Server audit logs one line per media server compared.
- **OvertureDB:** the **Contribute issue** link leaves **Reason for modification** for you to write, and its tooltip names what the issue replaces.
- **Storage:** uploaded images are kept for good in `uploads/` in the config folder, apart from the image cache, which moves from `cache/images` to `cache/`. Uploads in the cache move there at startup, each kept in the cache until its copy is verified. **Statistics** show uploads separately.
- **Storage:** every file Overture writes (images, artwork, themes, uploads, settings, backups) is on disk before it replaces the previous one, so a power cut leaves the old file or the new one.

### 🚨 Breaking Changes

- **Settings:** `TMDB_API_KEY` is removed. Set `TMDB_READ_ACCESS_TOKEN` to the **API Read Access Token** under **Settings -> API** on themoviedb.org; it is sent in a header, never in a URL. Until it is set, TMDB features are off.
- **Settings:** `MEDIA_SERVER`, `MEDIA_SERVER_URL`, `MEDIA_SERVER_API_KEY`, `MEDIA_SERVER_VERIFY_TLS` and `JELLYFIN_COLLECTIONS_PATH` are removed. Name the server instead: `MEDIA_SERVERS=Plex` with `MEDIA_SERVER_PLEX_TYPE=plex`, `MEDIA_SERVER_PLEX_URL`, `MEDIA_SERVER_PLEX_API_KEY` and, for Jellyfin, `MEDIA_SERVER_<NAME>_COLLECTIONS_PATH`. With the same type and URL, your library, choices and collections carry over.

### 🐛 Bug fixes

- **Collections:** renaming a group keeps it in the Sync and Assets schedules and selections that run it.
- **Collections:** Jellyfin 12 creates, edits, lists and syncs collections, including their members, which it shows only to a user.
- **Collections:** a Jellyfin or Emby library that groups movies into collections lists the movies, not the collection; syncing collections deleted such a collection.
- **Collections:** a managed collection takes over the collection Jellyfin or Emby made for the same TMDB collection under another name, instead of making a second one.
- **Collections:** a collection's images, kind and theme come from its copy on the first server in `MEDIA_SERVERS`.
- **Collections:** a new server copy of a collection gets its chosen art, instead of the sync failing with "Overture has uploaded no image to it"; Server audit's fix sends it the same way.
- **Collections:** syncing a collection whose server copy was deleted makes it again instead of failing.
- **Collections:** a managed Jellyfin collection gets its theme on its next sync when its BoxSet folder has none.
- **Collections:** Plex smart collections select actors and other values Plex leaves off its library list.
- **Collections:** Plex smart collections with an apostrophe in a text condition sync; Plex cannot match such text exactly, so **is** matches text starting and ending with it.
- **Collections:** a collection that needs no theme reports its theme complete after one is chosen or removed.
- **Collections:** a collection no server holds shows no server art instead of a broken image.
- **Collections:** **Jump to** in the configure view puts the section's header at the top, also for the last sections and while content above is loading.
- **Interface:** a tab left open while Overture is updated shows **Overture was updated** with **Reload** instead of becoming unresponsive, and over HTTPS keeps working until then; a page that cannot be loaded says so.
- **Media servers:** Jellyfin and Emby show the background Overture writes; the backgrounds they downloaded are removed first.
- **Media servers:** Emby keeps a collection's sort title through refreshes.
- **Operations:** a busy Assets run no longer fails with "QueuePool limit of size 5 overflow 0 reached".
- **Operations:** an Assets scan of a large library takes the same time per folder however many there are.
- **Operations:** a collection theme's log line says it was uploaded to the media server.
- **OvertureDB:** a collection's **Contribute issue** link includes the choices made since the collection was opened.
- **Themes:** a theme that failed to download is tried again once a download of it for that title has succeeded.

## 0.3.0 - 2026-11-15

### 🚀 Features

- **Interface:** **OvertureDB poster**, **OvertureDB background**, **OvertureDB season posters** and **OvertureDB theme** filters list the titles and collections whose choice for that slot matches OvertureDB's or differs from it; a choice only one side has is a difference.
- **Interface:** searching TMDB keeps sorting (relevance, title or year) and filters by whether your library or OvertureDB holds a title.
- **OvertureDB:** **Poster style** in the catalog's filters shows and edits a collection's individual, matte or overlay poster.
- **Collections:** `{source_summary}` and collections without a summary template take an MDBList list's description too, beside TMDB franchise and list overviews and TMDB people's biographies.
- **Collections:** **Contribute to OvertureDB as** on a collection's Poster tab picks whether the poster you choose is an individual, matte or overlay poster; OvertureDB offers all three of a collection's posters, each labelled with its style.

### 🌟 Enhancements

- **Interface:** art sources are named TPDb and TVDB on candidates, filters and messages; **Automatic art** lists the single sources before their combinations, and the art panel shows TMDB right after matched candidates and OvertureDB last.
- **Collections:** **OvertureDB posters** offers **Individual**, **Matte** and **Overlay** collection poster styles, and Overture reads version 4 of the OvertureDB catalog (`poster_url_individual`, `poster_url_matte` and `poster_url_overlay`).
- **OvertureDB:** the catalog's collections open at `/overturedb/collections` and are listed beside both Movies and Shows.
- **Interface:** database record rows are named by what they hold, such as **Background**; checkbox lists fit their labels.
- **Notifications:** titles name the run without an "Overture:" prefix.

### 🐛 Bug fixes

- **Notifications:** **Run now** on a schedule is a run you started, so rules limited to scheduled runs leave it out and the job panel no longer names the schedule.
- **OvertureDB:** clearing all art of a catalog movie or collection draft is saved instead of refused.
- **Interface:** auto-advance moves through TMDB results that open as catalog entries or collections, and counts a catalog collection's poster of the shown style.
- **Interface:** the sidebar search field shows no inner outline, and its search-by button fills the field's height.
- **OvertureDB:** a collection poster is exported and contributed as the style it was chosen as; changing **OvertureDB posters** no longer moves every chosen poster to the new style. Posters chosen before keep the style OvertureDB holds them as, else Individual.
- **Interface:** the sidebar's sort, group and shortcut labels and small caps headings are drawn at the type scale's smallest size instead of 10-12px, so they no longer look blocky at 100% zoom.
- **Assets:** runs wait out an image host's rate limit, such as ThePosterDB's, and try again instead of reporting the slot as an error; collection art is fetched once, without a separate request to measure it first.
- **Assets:** **Replace existing** skips a slot whose file is already the art a source picks instead of downloading it again and reporting it as downloaded.
- **Artwork:** matched candidates name their source, such as TMDB or ThePosterDB, and every candidate names a known source by its name.

### 🔒 Security

- **Authentication:** sign-in rate limiting reads the client address only from the `X-Forwarded-For` entries trusted proxies add, so a forged entry cannot share one limit between every client, and trusts a proxy reached over an IPv4-mapped IPv6 address by its IPv4 network.

## 0.2.0 - 2026-11-14

### 🚀 Features

- **Collections:** a collection can span several movie and show libraries, with its own criteria for each. Jellyfin and Emby hold one collection for them all; Plex holds one per library, kept alike. Movie and show collections share groups, listed together under the collections icon beside Movies and Shows.
- **Collections:** new conditions: **In a collection** (false makes a catch-all of every title no other collection holds), **TMDB ID**, **TVDB ID** and **IMDb ID**. TMDB conditions take links as well as IDs, TMDB and MDBList conditions can be searched by name, and a copied condition or group pastes into any criteria that can test it.
- **Collections:** sets can be split by production company, TMDB keyword and show status, and on Plex by video codec, audio codec and audio channels. Creating a set warns when another set already splits the same libraries alike.
- **Collections:** Plex smart collections can test any field Overture evaluates, such as original language or TMDB facts, through labels Overture keeps on the matching items.
- **Collections:** a Plex group can have a **Separator**, an empty collection titled after the group that sorts before its collections.
- **Collections:** **Automatic art** takes OvertureDB's art, TMDB's, or OvertureDB's then TMDB's, each optionally falling back to generated art, or always generates. **OvertureDB posters** chooses between each collection's own poster and a consistent layout every collection shares.
- **Artwork:** collection posters and backgrounds generated from the title in a dark, light or accent style, offered as **Generated** candidates and generated again when the title or group changes.
- **Artwork:** **Upload image**, or pasting an image, saves your own JPEG or PNG into any item, season or collection art slot; uploads count as saved choices Assets restores.
- **Artwork and themes:** removing art or a theme, for one title or for filtered titles and collections, can forget the choice, delete the local file and delete the media server's copy, in any combination.
- **Collections:** art Overture uploaded to collections shows from its image cache, and **Server audit** can compare it with the server's and upload it again. An inactive collection's art and theme can be chosen before the sync that puts it back on the server.
- **Sync:** a full sync can sync chosen collections besides or instead of whole groups, and schedules keep the choice.
- **Notifications:** `NOTIFY_URL` announces finished runs to Discord, Slack, Telegram, Gotify, ntfy or any service Apprise's API supports. **Notifications** in the menu chooses which runs of each kind are announced and sends a test.
- **OvertureDB:** **Contribute issue** opens the OvertureDB form for one library title, collection or catalog draft on GitHub, filled in.
- **Interface:** the database record of a title or collection lists every stored column of it and of its rows; the item filters can show one collection's titles; collections can be filtered by **Made as** and groups sorted by name, size, date added or last sync.
- **API:** `GET /api/library/items/{id}/record` and `GET /api/collections/{id}/record` return a record's stored rows, `GET /api/media-server/links` where the server's web app opens titles, and `GET /api/collections/{id}/art/{art_type}/generated/{style}` art generated from a collection's title.

### 🌟 Enhancements

- **Collections:** only **Sync** under Operations changes collections on the media server. Saving a collection, group or set stays in Overture and returns at once, and **Save and Sync** saves, then opens Sync with only that collection chosen. Collection syncs run on **Sync** schedules; the upgrade turns each enabled per-group or global collection schedule into one.
- **Collections:** Overture never deletes a collection it manages unless you do. Below its minimum, out of season or left out by its set, a collection only leaves the media server; one deleted on the server is made again by its next sync, and one without a server copy takes over the server's unmanaged collection of its title.
- **Media servers:** changing the media server, or a library moving on it, keeps your collections and groups with their art, themes and settings; the next sync makes them on the new server and resets what it cannot keep, such as Plex's visibility on Jellyfin and Emby.
- **Collections:** regular collections evaluate and sort criteria as Plex does, a show is in progress when one of its episodes is partly played, and sort titles leave out a leading "The", "A" or "An", as Plex does.
- **Collections:** a new collection starts from **Create** and, for a set, **Split by**, which fills in the names and order that suit its values; **Start from** and presets are gone, and the upgrade drops saved presets.
- **Collections:** without a summary template a collection takes its list's description; a smart collection never takes a **Custom** order, which Plex cannot apply to it; **Collection filtering** is offered only for smart collections; Radarr and Sonarr tags are written in the lowercase form they accept.
- **OvertureDB:** OvertureDB is on by default and syncs its catalog on the first start; its settings are under **Settings -> OvertureDB**. Overture reads version 3 of the catalog, which earlier versions cannot sync, and leaves out of exports themes OvertureDB refuses, shorter than 20 seconds or longer than 10 minutes.
- **Operations:** Collections is its own section in Assets, Sync and Server audit; art and themes download while a full sync runs; and runs are named after their Operations tab, such as "Assets art run", in notices, notifications and messages.
- **Artwork:** an Assets run compares OvertureDB's artwork with the local file as local image matching does, so with a looser threshold the same picture saved differently is taken instead of skipped.
- **Radarr and Sonarr:** every title **Request missing** adds is tagged `overture`, and its settings sit with the root folder, quality profile and search in their own section.
- **Settings:** new installs start with the Art & Themes workflow, auto-advance, auto-unmonitor once art and theme are complete, **Auto-search themes on load**, theme lengths of 20 to 600 seconds and collections of at least 2 members. Saved settings are kept.
- **Interface:** collections open at `/collections`; the sidebar, filters popup and settings fill their space at any width and on a phone; sections collapse from anywhere on their header and remember their state; lists are alphabetical; labels use sentence case.
- **Backups:** **Back up now** and saving **Backups to keep** apply the retention at once and say which backups it removed, and the backup list shows where backups are saved.
- **Database:** the upgrade converts stored data: titles keep their genres, people, labels and TMDB facts as shared values and movies every director, the server's libraries are recorded so their names show while it is offline, and OvertureDB's tables, job and schedule are named `catalog`.
- **API:** item art and theme routes move under `/api/library/items/{id}/art` and `/api/library/items/{id}/theme`, as collections' are; `/api/public-dataset` is `/api/catalog`, with `catalog.*` events. Collections drop `server_type` and `media_type`, a rule holds `libraries`, and a full sync's `collection_ids` replaces the collection and group sync routes, `GET /api/collections/{id}/sources` and the `to_server` query. Removals take `forget`, `delete_file` and `delete_from_server`.

### 🐛 Bug fixes

- **Assets:** a saved choice whose file was replaced outside Overture, such as a `poster.jpg` from Radarr or Sonarr metadata, or deleted since the last sync, is downloaded again.
- **Performance:** collection syncs, previews and library loading read only the values they need, so a collection syncs in moments instead of minutes and large libraries no longer run out of memory, and a burst of live updates no longer slows the page.
- **Sync:** Plex titles keep every genre, country, cast member, producer and label, so criteria on them no longer miss titles; Plex collection syncs send only what changed.
- **Collections:** Plex show smart collections made in Plex Web can be adopted, and operators Plex ignores, such as **Resolution is not**, are no longer offered.
- **Collections:** a set of smart collections is refused on Jellyfin and Emby, which have none, and TMDB facts no longer give movies a show status, last air date or networks.
- **Collections:** a poster uploaded to a Plex collection shows in Overture, and uploading a background no longer fails with a 502.
- **Collections:** **Delete group** asks what happens to the group's collections instead of doing nothing, and edits to a group's settings are no longer undone when the group is fetched again.
- **Artwork:** Assets runs that adopt perfect matches find a byte-identical candidate whose preview differs slightly from the original, and a season's local poster shows when its show has no media folder.
- **Interface:** auto-advance follows the sidebar in the order it showed when you reached a title, even when saving moves the title.
- **Interface:** reloading the page no longer announces runs that had already finished.
- **Interface:** a long summary no longer stretches the poster, and posters link to the media server only while the server holds the item.
- **Library:** TVDB links open by ID, so titles whose TVDB slug differs from their name no longer lead to a missing page.
- **Media servers:** an error answer to one request no longer marks the server unreachable, and an unsuccessful response names its HTTP status.

### 🔒 Security

- **Container:** the image applies Debian's security updates when it is built and leaves out `apt`, PyYAML and watchfiles, which Overture never uses.

## 0.1.0 - 2026-11-03

The first public release of Overture: artwork, collections and theme songs for
Plex, Jellyfin and Emby, kept as ordinary files beside your media.

### 🚀 Features

- **Artwork:** compare posters, backgrounds and season posters from your media
  server, TMDB and OvertureDB, ranked by resolution and by visual similarity to
  what you already have. Filter by aspect ratio and language, or paste an image
  URL.
- **Themes:** choose an OvertureDB or ThemerrDB theme, search YouTube with a
  duration limit or paste a link, preview it and save it as MP3 with optional
  loudness normalization.
- **Collections:** create and manage Plex, Jellyfin and Emby collections from
  nested criteria over library metadata, TMDB facts, franchises, people and
  lists, MDBList lists and Radarr or Sonarr tags. Collection sets build one
  collection per decade, genre, studio, network, language or other value, and
  presets cover charts, holidays, universes and more. On Plex, criteria can
  also become smart collections.
- Collections sync on a schedule, can be active only on chosen dates, request
  missing titles from Radarr or Sonarr, label or tag their members, and adopt
  collections made outside Overture.
- **Operations:** Sync imports your libraries and existing local files; Assets
  fills in artwork and themes from your chosen sources; Renamer standardizes
  asset filenames; Audit checks that the media server shows and plays the files
  on disk. Each runs now or on a schedule, for chosen libraries or collection
  groups.
- **OvertureDB:** browse the community catalog, save artwork and theme drafts
  for any title, including ones outside your library, and export them as a
  contribution.
- Review tools: coverage filters, auto-advance after saving, skipping completed
  items, coverage and storage statistics, and TMDB search for choosing artwork
  and themes before a title is in your library.
- Sign-in with a password, OpenID Connect or both, and read-only API keys for
  dashboards and scripts over the documented REST API.
- `MEDIA_SERVER=none` runs Overture without a media server, for curating
  OvertureDB.
- Scheduled and manual database backups, plus one before every database
  upgrade.
- An installable progressive web app for desktop and mobile.
- Signed multi-platform container images (`amd64`, `arm64`) on GHCR and Docker
  Hub, tagged with the full, minor and major version, and a native x86_64 Linux
  archive with a systemd service.
