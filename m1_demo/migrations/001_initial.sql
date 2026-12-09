
        CREATE TABLE IF NOT EXISTS rooms(id INTEGER PRIMARY KEY, name TEXT NOT NULL, area TEXT NOT NULL, opens INTEGER NOT NULL, closes INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS seats(id INTEGER PRIMARY KEY, room_id INTEGER NOT NULL REFERENCES rooms(id), label TEXT NOT NULL, outlet INTEGER NOT NULL, active INTEGER NOT NULL DEFAULT 1, UNIQUE(room_id,label));
        CREATE TABLE IF NOT EXISTS reservations(id INTEGER PRIMARY KEY, user TEXT NOT NULL, seat_id INTEGER NOT NULL REFERENCES seats(id), start TEXT NOT NULL, end TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'reserved', created TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS restrictions(id INTEGER PRIMARY KEY, source TEXT NOT NULL, external_id TEXT NOT NULL, room_id INTEGER NOT NULL REFERENCES rooms(id), start TEXT NOT NULL, end TEXT NOT NULL, active INTEGER NOT NULL DEFAULT 1, UNIQUE(source,external_id));
        CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY, user TEXT NOT NULL, reservation_id INTEGER NOT NULL REFERENCES reservations(id), kind TEXT NOT NULL, text TEXT NOT NULL, created TEXT NOT NULL, UNIQUE(reservation_id,kind));
        CREATE INDEX IF NOT EXISTS reservation_overlap ON reservations(seat_id,start,end,status);
