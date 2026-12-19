INSERT INTO places (id, name, level, municipality_key, parent_id)
VALUES
    ('de', 'Germany', 'federal', NULL, NULL),
    ('de-by', 'Bavaria', 'state', NULL, 'de'),
    ('de-by-passau', 'Passau', 'municipal', '09262000', 'de-by')
ON CONFLICT (id) DO UPDATE SET
    name = EXCLUDED.name,
    level = EXCLUDED.level,
    municipality_key = EXCLUDED.municipality_key,
    parent_id = EXCLUDED.parent_id;

INSERT INTO laws (id, short_name, title, level, issuer, place_id)
VALUES
    ('de/baunvo', 'BauNVO', 'Baunutzungsverordnung', 'federal', 'Bund', 'de'),
    ('by/baybo', 'BayBO', 'Bayerische Bauordnung', 'state', 'Freistaat Bayern', 'de-by'),
    ('by-passau/stpls', 'StplS', 'Stellplatzsatzung der Stadt Passau', 'municipal', 'Stadt Passau', 'de-by-passau'),
    ('by-passau/werbeanlagen', 'WerbeanlagenS', 'Werbeanlagensatzung der Stadt Passau', 'municipal', 'Stadt Passau', 'de-by-passau'),
    ('by-passau/stadtbild', 'StadtbildS', 'Stadtbildsatzung der Stadt Passau', 'municipal', 'Stadt Passau', 'de-by-passau')
ON CONFLICT (id) DO UPDATE SET
    short_name = EXCLUDED.short_name,
    title = EXCLUDED.title,
    level = EXCLUDED.level,
    issuer = EXCLUDED.issuer,
    place_id = EXCLUDED.place_id;
