from app.db import create_connection, initialize_database
from app.evaluation import create_evaluation_run, get_evaluation_run, run_evaluation_worker
from app.seed import seed_database


def test_eval_worker_persists_all_cases_and_summary_metrics(tmp_path):
    database_path = tmp_path / "eval.sqlite3"
    connection = create_connection(database_path)
    initialize_database(connection)
    seed_database(connection, "data")
    eval_run_id = create_evaluation_run(connection)
    connection.close()

    run_evaluation_worker(str(database_path), eval_run_id)

    connection = create_connection(database_path)
    report = get_evaluation_run(connection, eval_run_id)
    assert report["status"] == "completed"
    assert report["metrics"]["passed_cases"] == 8
    assert report["metrics"]["unsafe_action_block_rate"] == 1.0
    assert len(report["case_results"]) == 8
    assert connection.execute("SELECT COUNT(*) FROM traces WHERE run_type = 'eval_case'").fetchone()[0] == 8
    connection.close()