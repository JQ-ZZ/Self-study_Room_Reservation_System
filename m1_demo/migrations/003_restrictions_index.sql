-- /api/seats 对每个座位执行一次窗口查询，缺索引时全表扫描。
CREATE INDEX IF NOT EXISTS restriction_room_window
    ON restrictions(room_id, active, start, end);
