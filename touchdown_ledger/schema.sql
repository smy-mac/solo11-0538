CREATE TABLE cases (
    id TEXT NOT NULL PRIMARY KEY,
    seed TEXT NOT NULL,
    minute INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    version INTEGER NOT NULL,
    last_rain TEXT NOT NULL
);
CREATE TABLE events (
    case_id TEXT NOT NULL REFERENCES cases(id),
    id TEXT NOT NULL,
    version INTEGER NOT NULL,
    minute INTEGER NOT NULL,
    seq INTEGER NOT NULL,
    original TEXT NOT NULL,
    result TEXT NOT NULL,
    accepted_request TEXT NOT NULL,
    FOREIGN KEY(case_id, accepted_request) REFERENCES receipts(case_id,id) DEFERRABLE INITIALLY DEFERRED,
    PRIMARY KEY (case_id, id), UNIQUE (case_id, version), UNIQUE (case_id, minute, seq)
);
CREATE TABLE receipts (
    case_id TEXT NOT NULL REFERENCES cases(id),
    id TEXT NOT NULL,
    original TEXT NOT NULL,
    result TEXT NOT NULL,
    PRIMARY KEY (case_id, id)
);
CREATE TABLE sections (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id)
);
CREATE TABLE aircraft (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id)
);
CREATE TABLE devices (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id)
);
CREATE TABLE landings (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id)
);
CREATE TABLE deposits (
    case_id TEXT NOT NULL, id TEXT NOT NULL, section TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id,section), FOREIGN KEY(case_id,id) REFERENCES landings(case_id,id),
    FOREIGN KEY(case_id,section) REFERENCES sections(case_id,id)
);
CREATE TABLE rain (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id)
);
CREATE TABLE grooves (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, section TEXT NOT NULL,
    data TEXT NOT NULL, PRIMARY KEY(case_id,id), FOREIGN KEY(case_id,section) REFERENCES sections(case_id,id)
);
CREATE TABLE minutes (
    case_id TEXT NOT NULL REFERENCES cases(id), id INTEGER NOT NULL, rain TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id), FOREIGN KEY(case_id,rain) REFERENCES rain(case_id,id)
);
CREATE TABLE water (
    case_id TEXT NOT NULL, id INTEGER NOT NULL, section TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id,section), FOREIGN KEY(case_id,id) REFERENCES minutes(case_id,id),
    FOREIGN KEY(case_id,section) REFERENCES sections(case_id,id)
);
CREATE TABLE calibrations (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, device TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id), FOREIGN KEY(case_id,device) REFERENCES devices(case_id,id)
);
CREATE TABLE orders (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, section TEXT NOT NULL,
    state TEXT NOT NULL CHECK(state IN ('ACTIVE','COMPLETE')), data TEXT NOT NULL,
    PRIMARY KEY(case_id,id), FOREIGN KEY(case_id,section) REFERENCES sections(case_id,id)
);
CREATE UNIQUE INDEX active_work ON orders(case_id,section) WHERE state='ACTIVE';
CREATE TABLE strips (
    case_id TEXT NOT NULL, id TEXT NOT NULL, work TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id), FOREIGN KEY(case_id,work) REFERENCES orders(case_id,id)
);
CREATE TABLE measurements (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, section TEXT NOT NULL,
    calibration TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(case_id,id),
    FOREIGN KEY(case_id,section) REFERENCES sections(case_id,id),
    FOREIGN KEY(case_id,calibration) REFERENCES calibrations(case_id,id)
);
CREATE TABLE handovers (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id)
);
CREATE TABLE snapshots (
    case_id TEXT NOT NULL REFERENCES cases(id), minute INTEGER NOT NULL, seq INTEGER NOT NULL,
    data TEXT NOT NULL, PRIMARY KEY(case_id,minute,seq)
);
CREATE TABLE audits (
    case_id TEXT NOT NULL REFERENCES cases(id), id TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id)
);
CREATE TABLE audit_paths (
    case_id TEXT NOT NULL, id TEXT NOT NULL, audit TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id), FOREIGN KEY(case_id,audit) REFERENCES audits(case_id,id)
);
CREATE TABLE gauges (
    case_id TEXT NOT NULL, id TEXT NOT NULL, section TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id), FOREIGN KEY(case_id,section) REFERENCES sections(case_id,id)
);
CREATE TABLE audit_adjustments (
    case_id TEXT NOT NULL, id TEXT NOT NULL, section TEXT NOT NULL, data TEXT NOT NULL,
    PRIMARY KEY(case_id,id,section), FOREIGN KEY(case_id,id) REFERENCES audits(case_id,id),
    FOREIGN KEY(case_id,section) REFERENCES sections(case_id,id)
);
