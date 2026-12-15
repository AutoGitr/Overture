## Criteria from the media server

| Criterion                        | Values    | Plex, regular | Plex, smart                                | Jellyfin      | Emby          |
| -------------------------------- | --------- | ------------- | ------------------------------------------ | ------------- | ------------- |
| Actor                            | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Audience rating                  | Number    | Movies, shows | Movies, shows (by label)                   | Movies, shows | Movies, shows |
| Audio channels                   | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Audio codec                      | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Audio language                   | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Bitrate (Mbps)                   | Number    | Movies        | Movies, shows                              | Movies        | Movies        |
| Collection                       | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Content rating                   | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Country                          | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Critic rating                    | Number    | Movies, shows | Movies, shows (by label)                   | Movies, shows | Movies, shows |
| Date added                       | Date      | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Decade                           | Number    | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Director                         | Tag       | Movies        | Movies                                     | Movies        | Movies        |
| Dolby Atmos                      | Yes or no | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Dolby Vision                     | Yes or no | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Duration (minutes)               | Number    | Movies        | Movies                                     | Movies        | Movies        |
| Edition                          | Text      | Movies        | Movies                                     | -             | -             |
| Episode added                    | Date      | -             | Shows                                      | -             | -             |
| Episode last played              | Date      | -             | Shows                                      | -             | -             |
| File size (GB)                   | Number    | Movies        | Movies, shows                              | Movies        | Movies        |
| Folder                           | Text      | Movies, shows | Movies, shows (by label)                   | Movies, shows | Movies, shows |
| Genre                            | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| HDR                              | Yes or no | Movies, shows | Movies, shows (without _is not_ for shows) | Movies, shows | Movies, shows |
| HDR10+                           | Yes or no | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| IMDb ID                          | Tag       | Movies, shows | Movies, shows (by label)                   | Movies, shows | Movies, shows |
| In a collection                  | Yes or no | Movies, shows | Movies, shows (by label)                   | Movies, shows | Movies, shows |
| In progress                      | Yes or no | Movies, shows | Movies, shows (without _is not_ for shows) | -             | -             |
| Label (Tag on Jellyfin and Emby) | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Last played                      | Date      | Movies, shows | Movies, shows                              | -             | -             |
| Minimum age                      | Number    | -             | Movies, shows                              | -             | -             |
| Plays                            | Number    | Movies        | Movies                                     | -             | -             |
| Producer                         | Tag       | Movies        | Movies                                     | Movies        | Movies        |
| Release date                     | Date      | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Resolution                       | Tag       | Movies, shows | Movies, shows (without _is not_)           | Movies, shows | Movies, shows |
| Studio                           | Text      | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Subtitle codec                   | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Subtitle language                | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Title                            | Text      | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| TMDB ID                          | Tag       | Movies, shows | Movies, shows (by label)                   | Movies, shows | Movies, shows |
| TVDB ID                          | Tag       | Movies, shows | Movies, shows (by label)                   | Movies, shows | Movies, shows |
| Unplayed                         | Yes or no | Movies, shows | Movies, shows                              | -             | -             |
| User rating                      | Number    | Movies, shows | Movies, shows                              | -             | -             |
| Versions                         | Number    | Movies        | Movies (by label)                          | -             | -             |
| Video codec                      | Tag       | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |
| Writer                           | Tag       | Movies        | Movies                                     | Movies        | Movies        |
| Year                             | Number    | Movies, shows | Movies, shows                              | Movies, shows | Movies, shows |

## Criteria from TMDB

| Criterion          | Values | Plex, regular | Plex, smart              | Jellyfin      | Emby          |
| ------------------ | ------ | ------------- | ------------------------ | ------------- | ------------- |
| Last aired         | Date   | Shows         | Shows (by label)         | Shows         | Shows         |
| Network            | Tag    | Shows         | Shows (by label)         | Shows         | Shows         |
| Origin country     | Tag    | Movies, shows | Movies, shows (by label) | Movies, shows | Movies, shows |
| Original language  | Tag    | Movies, shows | Movies, shows (by label) | Movies, shows | Movies, shows |
| Production company | Tag    | Movies, shows | Movies, shows (by label) | Movies, shows | Movies, shows |
| Show status        | Tag    | Shows         | Shows (by label)         | Shows         | Shows         |
| Streaming on       | Tag    | Movies, shows | Movies, shows (by label) | Movies, shows | Movies, shows |
| TMDB keyword       | Tag    | Movies, shows | Movies, shows (by label) | Movies, shows | Movies, shows |
| TMDB rating        | Number | Movies, shows | Movies, shows (by label) | Movies, shows | Movies, shows |
| TMDB votes         | Number | Movies, shows | Movies, shows (by label) | Movies, shows | Movies, shows |

## Operators

| Values    | Operators                                                          |
| --------- | ------------------------------------------------------------------ |
| Text      | is, is not, contains, does not contain, starts with, ends with     |
| Tag       | is, is not                                                         |
| Number    | is, is not, is greater than, is at least, is less than, is at most |
| Date      | in the last (days), not in the last (days), is before, is after    |
| Yes or no | is, is not                                                         |

## Lists and tags

| List or tag     | Selects       | Needs   | Finds missing titles |
| --------------- | ------------- | ------- | -------------------- |
| TMDB franchise  | Movies        | TMDB    | Yes                  |
| TMDB title list | Movies, shows | -       | Yes                  |
| TMDB list       | Movies, shows | TMDB    | Yes                  |
| TMDB person     | Movies, shows | TMDB    | Yes                  |
| TMDB chart      | Movies, shows | TMDB    | Yes                  |
| MDBList         | Movies, shows | MDBList | Yes                  |
| Radarr tags     | Movies        | Radarr  | No                   |
| Sonarr tags     | Shows         | Sonarr  | No                   |

## TMDB charts

| TMDB chart         | Holds         |
| ------------------ | ------------- |
| Popular            | Movies, shows |
| Top rated          | Movies, shows |
| Trending today     | Movies, shows |
| Trending this week | Movies, shows |
| In cinemas         | Movies        |
| Coming soon        | Movies        |
| Airing today       | Shows         |
| Airing this week   | Shows         |

## Orders

| Order                               | Plex, regular | Plex, smart   | Jellyfin      | Emby          |
| ----------------------------------- | ------------- | ------------- | ------------- | ------------- |
| Custom (manual or source order)     | Movies, shows | -             | -             | -             |
| Release date (oldest first)         | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Release date (newest first)         | Movies, shows | Movies, shows | -             | -             |
| Title (A to Z)                      | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Title (Z to A)                      | Movies, shows | Movies, shows | -             | -             |
| Date added (newest first)           | Movies, shows | Movies, shows | -             | -             |
| Date added (oldest first)           | Movies, shows | Movies, shows | -             | -             |
| Critic rating (highest first)       | Movies, shows | Movies, shows | -             | -             |
| Critic rating (lowest first)        | Movies, shows | Movies, shows | -             | -             |
| Audience rating (highest first)     | Movies, shows | Movies, shows | -             | -             |
| Audience rating (lowest first)      | Movies, shows | Movies, shows | -             | -             |
| User rating (highest first)         | Movies, shows | Movies, shows | -             | -             |
| User rating (lowest first)          | Movies, shows | Movies, shows | -             | -             |
| Duration (longest first)            | Movies        | Movies        | -             | -             |
| Duration (shortest first)           | Movies        | Movies        | -             | -             |
| Plays (most first)                  | Movies        | Movies        | -             | -             |
| Plays (fewest first)                | Movies        | Movies        | -             | -             |
| Last played (most recent first)     | Movies, shows | Movies, shows | -             | -             |
| Last played (least recent first)    | Movies, shows | Movies, shows | -             | -             |
| Latest episode added (newest first) | -             | Shows         | -             | -             |
| Latest episode added (oldest first) | -             | Shows         | -             | -             |
| Unplayed episodes (most first)      | -             | Shows         | -             | -             |
| Unplayed episodes (fewest first)    | -             | Shows         | -             | -             |
| Random                              | Movies, shows | Movies, shows | -             | -             |

## Collection sets

| Split by             | Plex, regular | Plex, smart   | Jellyfin      | Emby          |
| -------------------- | ------------- | ------------- | ------------- | ------------- |
| Actors               | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Audio channels       | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Audio codecs         | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Audio languages      | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Content ratings      | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Countries            | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Custom               | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Decades              | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Directors            | Movies        | Movies        | Movies        | Movies        |
| Editions             | Movies        | Movies        | -             | -             |
| Genres               | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Labels               | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Networks             | Shows         | Shows         | Shows         | Shows         |
| Origin countries     | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Original languages   | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Producers            | Movies        | Movies        | Movies        | Movies        |
| Production companies | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Resolutions          | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Show statuses        | Shows         | Shows         | Shows         | Shows         |
| Streaming services   | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Studios              | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Subtitle languages   | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| TMDB franchises      | Movies        | Movies        | Movies        | Movies        |
| TMDB keywords        | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Video codecs         | Movies, shows | Movies, shows | Movies, shows | Movies, shows |
| Writers              | Movies        | Movies        | Movies        | Movies        |
| Years                | Movies, shows | Movies, shows | Movies, shows | Movies, shows |

## Library status

| Library status            | Values    | Titles        |
| ------------------------- | --------- | ------------- |
| Art status                | Tag       | Movies, shows |
| Background source         | Tag       | Movies, shows |
| Background status         | Tag       | Movies, shows |
| Background width          | Number    | Movies, shows |
| Incorrect aspect ratio    | Yes or no | Movies, shows |
| Metadata issue            | Tag       | Movies, shows |
| Monitored                 | Yes or no | Movies, shows |
| OvertureDB background     | Tag       | Movies, shows |
| OvertureDB complete       | Yes or no | Movies, shows |
| OvertureDB poster         | Tag       | Movies, shows |
| OvertureDB season posters | Tag       | Shows         |
| OvertureDB theme          | Tag       | Movies, shows |
| Poster source             | Tag       | Movies, shows |
| Poster status             | Tag       | Movies, shows |
| Poster width              | Number    | Movies, shows |
| Season posters source     | Tag       | Shows         |
| Season posters status     | Tag       | Shows         |
| Season posters width      | Number    | Shows         |
| Theme length (seconds)    | Number    | Movies, shows |
| Theme source              | Tag       | Movies, shows |
| Theme status              | Tag       | Movies, shows |
| ThemerrDB has a theme     | Yes or no | Movies, shows |
