from alfredo import config, db


def test_work_conn_has_ext_columns(work_db):
    from alfredo.work.context import work_conn
    conn = work_conn()
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert "ext_status" in cols and "ext_url" in cols
    # uses the work DB file, not the personal one
    assert str(config.WORK_DB_PATH) == str(work_db)


def test_personal_init_has_no_ext_columns(tmp_db):
    conn = db.connect()            # defaults to config.DB_PATH (personal)
    db.init_db(conn)               # no extra columns
    cols = {r[1] for r in conn.execute("PRAGMA table_info(items)")}
    assert "ext_status" not in cols


def test_work_config_accessors(work_db):
    assert config.work_slack_user_id() == "U_TEST"
    assert config.work_slack_workspace() == "exampleworkspace"
    assert config.work_email() == "ramiro@example.com"
