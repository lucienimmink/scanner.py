# MusicBrainz IDs

[← README](../README.md)

The IDs of artists and albums come from the tags (as MusicBrainz Picard
writes them). For an artist or album without one, the scanner looks it up by name after
the scan: the artist name, or the album title with its album artist. Only an
exact match counts, as a guess can name the wrong artist.

With the [MetaBrainz canonical data](https://musicbrainz.org/doc/Canonical_MusicBrainz_data)
in the canonical folder (`secure/musicbrainz-canonical` in the destination,
or `--canonical`), the scanner looks there first, on disk: no request goes
out for what it has. Download a dump from
[data.metabrainz.org](https://data.metabrainz.org/pub/musicbrainz/canonical_data/)
and extract it there (`tar --zstd -xf musicbrainz-canonical-dump-….tar.zst`):
the scanner finds `canonical_musicbrainz_data.csv` in the folder or below
it, the newest when there are several. The first lookup after a new dump
reads it whole and writes an index of it next to it,
`canonical-index.sqlite`: that takes a few minutes on a NAS, and later
lookups take a moment. Without Python's `sqlite3`, or when the index cannot
be written, each lookup reads the file whole. An artist name must belong to
one artist only; an album takes the release that most of its recordings
name, and a compilation is matched by the artists of its tracks. A name
that was not found is looked up again once the file is newer.

What the canonical data does not have, or all of it without the canonical
data, goes to web services, asked in turn until one finds the ID:

| Service | Used | Matches |
| --- | --- | --- |
| [ListenBrainz](https://listenbrainz.org/) MBID mapper | with `LISTENBRAINZ_TOKEN`, a user token from [your settings](https://listenbrainz.org/settings/) | A track of the artist or album, with its album: the artist credit and album title it answers must be the ones asked for. It keeps answering while MusicBrainz sheds search load. |
| MusicBrainz search | always | The artist name, or the album title with its artist credit |
| [Last.fm](https://www.last.fm/api) | with `LASTFM_API_KEY` | The artist name, or the album title with its artist. Its IDs are at times out of date, so it comes last. |

`--skip` leaves a service out, for instance while it is slow. A name it
was not asked about is asked again once it is no longer skipped.

Each sends one request a second (Last.fm two). When one is busy (HTTP 429
or 5xx; MusicBrainz also answers 503 to everyone while it sheds search
load), the scanner waits longer between tries and between requests. After
about two minutes without an answer, without network, or when it refuses the
token or key, that service is left out until the next scan, and the others
go on; the lookup stops when none is left. The collection is written either
way.

Each answer is kept in the state file, with the source of a found ID and
the sources asked for a name that was not found: a found ID is not looked up
again, and a name that was not found is looked up again after 30 days, once
the canonical data is newer, or as soon as a source is there that was not
asked (a token or key set since, or the web services after the canonical
data). A name is only kept as not found when every source answered: one
left out is asked again at the next scan.

While the lookup runs, `progress.txt` holds `lookup:<percent>` of its
current step, and `lookup-progress.json` what it does, for a server to show
(written at most once a second, and removed when the lookup ends):

| Field | Holds |
| --- | --- |
| `step` | `indexing`: writing the index of the canonical data; `reading`: reading the canonical data whole, without an index; `searching`: asking the sources about each artist and album |
| `source` | The source asked now: `canonical data`, `ListenBrainz`, `MusicBrainz` or `Last.fm` |
| `done`, `total` | Artists and albums looked up, and to look up |
| `found` | IDs found so far |
| `current` | The artist, or `artist – album`, looked up now |
| `unavailable` | Web services left out until the next scan |
