CREATE TABLE common_outbox (
    id INTEGER PRIMARY KEY, kind TEXT NOT NULL, payload TEXT NOT NULL,
    delivered INTEGER NOT NULL DEFAULT 0, attempts INTEGER NOT NULL DEFAULT 0,
    next_run REAL NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT ''
);
CREATE TRIGGER notify_message AFTER INSERT ON messages BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('notifications',json_object(
        'event_id','message-'||NEW.id,'user_id',NEW.user,'text',NEW.text));
END;
CREATE TRIGGER audit_booking AFTER INSERT ON reservations BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('notifications',json_object(
        'event_id','booking-'||NEW.id,'user_id',NEW.user,'text','座位预约成功：'||NEW.start||' 至 '||NEW.end));
    INSERT INTO common_outbox(kind,payload) VALUES('audit',json_object(
        'event_id',lower(hex(randomblob(16))),'actor',NEW.user,'action','reservation_created',
        'target',CAST(NEW.id AS TEXT),'detail','座位预约已创建'));
END;
CREATE TRIGGER audit_booking_state AFTER UPDATE OF status ON reservations WHEN OLD.status<>NEW.status BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('notifications',json_object(
        'event_id','booking-'||NEW.id||'-'||NEW.status,'user_id',NEW.user,'text','预约状态更新：'||NEW.status));
    INSERT INTO common_outbox(kind,payload) VALUES('audit',json_object(
        'event_id',lower(hex(randomblob(16))),'actor',current_actor(),'action','reservation_'||NEW.status,
        'target',CAST(NEW.id AS TEXT),'detail',OLD.status||' → '||NEW.status));
END;
CREATE TRIGGER audit_room AFTER UPDATE ON rooms BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('audit',json_object(
        'event_id',lower(hex(randomblob(16))),'actor',current_actor(),'action','room_updated',
        'target',CAST(NEW.id AS TEXT),'detail',NEW.name));
END;
CREATE TRIGGER audit_seat AFTER UPDATE ON seats BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('audit',json_object(
        'event_id',lower(hex(randomblob(16))),'actor',current_actor(),'action','seat_updated',
        'target',CAST(NEW.id AS TEXT),'detail',NEW.label));
END;
CREATE TRIGGER audit_restriction AFTER INSERT ON restrictions BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('audit',json_object(
        'event_id',lower(hex(randomblob(16))),'actor',current_actor(),'action','restriction_created',
        'target',NEW.source||':'||NEW.external_id,'detail','教室 '||NEW.room_id));
END;
CREATE TRIGGER audit_release AFTER UPDATE OF active ON restrictions WHEN OLD.active<>NEW.active BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('audit',json_object(
        'event_id',lower(hex(randomblob(16))),'actor',current_actor(),'action','restriction_released',
        'target',NEW.source||':'||NEW.external_id,'detail','教室 '||NEW.room_id));
END;

CREATE TRIGGER audit_room_create AFTER INSERT ON rooms WHEN current_actor()<>'system' BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('audit',json_object(
        'event_id',lower(hex(randomblob(16))),'actor',current_actor(),'action','room_created',
        'target',CAST(NEW.id AS TEXT),'detail',NEW.name));
END;
CREATE TRIGGER audit_seat_create AFTER INSERT ON seats WHEN current_actor()<>'system' BEGIN
    INSERT INTO common_outbox(kind,payload) VALUES('audit',json_object(
        'event_id',lower(hex(randomblob(16))),'actor',current_actor(),'action','seat_created',
        'target',CAST(NEW.id AS TEXT),'detail',NEW.label));
END;
