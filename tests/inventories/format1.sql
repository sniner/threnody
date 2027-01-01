BEGIN TRANSACTION;
CREATE TABLE album (
    id INTEGER PRIMARY KEY,
    folder TEXT NOT NULL UNIQUE,
    folder_artist_id INTEGER NOT NULL REFERENCES artist(id),
    title TEXT NOT NULL,
    year INTEGER,
    original_year INTEGER,
    date TEXT,
    musicbrainz_id TEXT,
    scanned TEXT NOT NULL
);
INSERT INTO "album" VALUES(1,'AC-DC/Live (1992)',1,'Live',1992,NULL,NULL,NULL,'2000-01-01');
INSERT INTO "album" VALUES(2,'Björk/Björk – Début (1993) [ripped]',3,'Début',1993,NULL,NULL,NULL,'2000-01-01');
INSERT INTO "album" VALUES(3,'Frédéric Chopin/Études [vinyl]/CD 1',5,'CD 1',NULL,NULL,NULL,NULL,'2000-01-01');
INSERT INTO "album" VALUES(4,'Frédéric Chopin/Études [vinyl]/CD 2',5,'CD 2',NULL,NULL,NULL,NULL,'2000-01-01');
CREATE TABLE album_marker (
    album_id INTEGER NOT NULL REFERENCES album(id) ON DELETE CASCADE,
    marker TEXT NOT NULL,
    PRIMARY KEY (album_id, marker)
);
INSERT INTO "album_marker" VALUES(2,'ripped');
CREATE TABLE artist (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
INSERT INTO "artist" VALUES(1,'AC-DC');
INSERT INTO "artist" VALUES(2,'AC/DC');
INSERT INTO "artist" VALUES(3,'Björk');
INSERT INTO "artist" VALUES(4,'Björk');
INSERT INTO "artist" VALUES(5,'Frédéric Chopin');
INSERT INTO "artist" VALUES(6,'Frédéric Chopin');
CREATE TABLE genre (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE COLLATE NOCASE
);
INSERT INTO "genre" VALUES(1,'Rock');
INSERT INTO "genre" VALUES(2,'Électro');
INSERT INTO "genre" VALUES(3,'Classical');
CREATE TABLE meta (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
INSERT INTO "meta" VALUES('format','1');
INSERT INTO "meta" VALUES('exclude','[]');
INSERT INTO "meta" VALUES('source','/music');
INSERT INTO "meta" VALUES('scanned','2000-01-01T00:00:00');
CREATE TABLE track (
    id INTEGER PRIMARY KEY,
    album_id INTEGER NOT NULL REFERENCES album(id) ON DELETE CASCADE,
    file TEXT NOT NULL,
    size INTEGER NOT NULL,
    mtime_ns INTEGER NOT NULL,
    disc INTEGER,
    number INTEGER,
    title TEXT,
    format TEXT NOT NULL,
    lossless INTEGER NOT NULL,
    duration REAL,
    bitrate INTEGER,
    sample_rate INTEGER,
    bit_depth INTEGER,
    channels INTEGER,
    album_tag TEXT,
    date TEXT,
    original_date TEXT,
    musicbrainz_album_id TEXT,
    error TEXT,
    UNIQUE (album_id, file)
);
INSERT INTO "track" VALUES(1,1,'01 Thunder.flac',15,5,NULL,NULL,'Thunder','flac',1,9.0,900000,44100,16,2,'Live',NULL,NULL,NULL,NULL);
INSERT INTO "track" VALUES(2,2,'01 Crying.flac',22,1,NULL,NULL,'Crying','flac',1,9.0,900000,44100,16,2,'Début',NULL,NULL,NULL,NULL);
INSERT INTO "track" VALUES(3,2,'02 Más.flac',30,2,NULL,NULL,'Más','flac',1,9.0,900000,44100,16,2,'Début',NULL,NULL,NULL,NULL);
INSERT INTO "track" VALUES(4,3,'01 Étude.flac',28,3,NULL,NULL,'Étude','flac',1,9.0,900000,44100,16,2,NULL,NULL,NULL,NULL,NULL);
INSERT INTO "track" VALUES(5,4,'01 Étude.flac',28,4,NULL,NULL,'Étude','flac',1,9.0,900000,44100,16,2,NULL,NULL,NULL,NULL,NULL);
CREATE TABLE track_credit (
    track_id INTEGER NOT NULL REFERENCES track(id) ON DELETE CASCADE,
    artist_id INTEGER NOT NULL REFERENCES artist(id),
    role TEXT NOT NULL,
    PRIMARY KEY (track_id, artist_id, role)
);
INSERT INTO "track_credit" VALUES(1,2,'artist');
INSERT INTO "track_credit" VALUES(2,4,'artist');
INSERT INTO "track_credit" VALUES(3,4,'artist');
INSERT INTO "track_credit" VALUES(4,6,'artist');
INSERT INTO "track_credit" VALUES(5,6,'artist');
CREATE TABLE track_genre (
    track_id INTEGER NOT NULL REFERENCES track(id) ON DELETE CASCADE,
    genre_id INTEGER NOT NULL REFERENCES genre(id),
    PRIMARY KEY (track_id, genre_id)
);
INSERT INTO "track_genre" VALUES(1,1);
INSERT INTO "track_genre" VALUES(2,2);
INSERT INTO "track_genre" VALUES(3,2);
INSERT INTO "track_genre" VALUES(4,3);
INSERT INTO "track_genre" VALUES(5,3);
CREATE INDEX track_album ON track(album_id);
CREATE INDEX track_credit_artist ON track_credit(artist_id, role);
CREATE INDEX track_genre_genre ON track_genre(genre_id);
CREATE VIEW album_genre AS
    SELECT DISTINCT t.album_id, g.id AS genre_id, g.name AS genre
    FROM track t
    JOIN track_genre tg ON tg.track_id = t.id
    JOIN genre g ON g.id = tg.genre_id;
CREATE VIEW album_credit AS
    SELECT DISTINCT t.album_id, c.role, a.id AS artist_id, a.name AS artist
    FROM track t
    JOIN track_credit c ON c.track_id = t.id
    JOIN artist a ON a.id = c.artist_id;
CREATE VIEW album_overview AS
    SELECT al.id, fa.name AS folder_artist, al.title, al.year, al.original_year,
        (SELECT group_concat(genre, '; ') FROM
            (SELECT genre FROM album_genre WHERE album_id = al.id ORDER BY genre)
        ) AS genres,
        (SELECT group_concat(artist, '; ') FROM
            (SELECT artist FROM album_credit
             WHERE album_id = al.id AND role = 'album_artist' ORDER BY artist)
        ) AS album_artists,
        (SELECT group_concat(artist, '; ') FROM
            (SELECT artist FROM album_credit
             WHERE album_id = al.id AND role = 'composer' ORDER BY artist)
        ) AS composers,
        COUNT(t.id) AS tracks,
        CAST(ROUND(COALESCE(SUM(t.duration), 0) / 60) AS INTEGER) AS minutes,
        (SELECT group_concat(format, '/') FROM
            (SELECT DISTINCT format FROM track WHERE album_id = al.id ORDER BY format)
        ) AS formats,
        MIN(t.lossless) AS lossless,
        MIN(t.bitrate) / 1000 AS min_kbps,
        MAX(t.sample_rate) AS sample_rate,
        MAX(t.bit_depth) AS bit_depth,
        (SELECT group_concat(marker, ' ') FROM
            (SELECT marker FROM album_marker WHERE album_id = al.id ORDER BY marker)
        ) AS markers,
        al.folder
    FROM album al
    JOIN artist fa ON fa.id = al.folder_artist_id
    LEFT JOIN track t ON t.album_id = al.id
    GROUP BY al.id;
CREATE VIEW genre_overview AS
    SELECT g.name AS genre,
        COUNT(DISTINCT t.album_id) AS albums,
        COUNT(t.id) AS tracks,
        ROUND(SUM(t.duration) / 3600, 1) AS hours
    FROM genre g
    JOIN track_genre tg ON tg.genre_id = g.id
    JOIN track t ON t.id = tg.track_id
    GROUP BY g.id
    ORDER BY albums DESC, g.name;
CREATE VIEW decade_overview AS
    SELECT (COALESCE(original_year, year) / 10) * 10 AS decade,
        COUNT(*) AS albums
    FROM album
    GROUP BY decade
    ORDER BY decade;
CREATE VIEW artist_overview AS
    SELECT a.name AS folder_artist,
        COUNT(DISTINCT al.id) AS albums,
        COUNT(t.id) AS tracks,
        ROUND(SUM(t.duration) / 3600, 1) AS hours,
        (SELECT group_concat(genre, '; ') FROM
            (SELECT DISTINCT ag.genre FROM album_genre ag
             JOIN album x ON x.id = ag.album_id
             WHERE x.folder_artist_id = a.id ORDER BY ag.genre)
        ) AS genres
    FROM artist a
    JOIN album al ON al.folder_artist_id = a.id
    LEFT JOIN track t ON t.album_id = al.id
    GROUP BY a.id
    ORDER BY albums DESC, a.name;
CREATE VIEW credit_overview AS
    SELECT role, artist,
        COUNT(DISTINCT album_id) AS albums
    FROM album_credit
    GROUP BY role, artist_id
    ORDER BY role, albums DESC, artist;
COMMIT;
