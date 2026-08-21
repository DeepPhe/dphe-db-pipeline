from dphe_db_pipeline.postgres import mask_database_url


def test_mask_database_url_masks_password_when_user_and_password_match() -> None:
    masked = mask_database_url("postgresql://dphe:dphe@localhost:55432/dphe")

    assert masked == "postgresql://dphe:***@localhost:55432/dphe"
