"""APScheduler - 매월 말일 스케줄 자동생성"""
from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger
from datetime import datetime
import calendar
from db import get_db, close_db


def create_scheduler(app):
    """Flask 앱에 APScheduler 연결"""
    scheduler = BackgroundScheduler()
    scheduler.api_enabled = True

    # 매월 말일 23:50에 다음 달 스케줄 자동생성
    scheduler.add_job(
        func=run_schedule_generation,
        trigger=CronTrigger(day='last', hour=23, minute=50),
        id='monthly_schedule_generation',
        name='월말 스케줄 자동생성',
        replace_existing=True,
    )

    scheduler.start()
    print("APScheduler 시작: 매월 말일 23:50에 스케줄 자동생성")

    # 앱 종료 시 스케줄러 shutdown
    @app.teardown_appcontext
    def shutdown_scheduler(exception=None):
        if not scheduler.running:
            scheduler.shutdown()

    return scheduler


def run_schedule_generation():
    """스케줄 자동생성 실행 (APScheduler에서 호출)"""
    from utils import generate_monthly_schedules
    from init_db import init_database

    # DB 초기화 보장
    init_database()

    now = datetime.now()
    year = now.year
    month = now.month + 1  # 다음 달
    if month > 12:
        month = 1
        year += 1

    try:
        count = generate_monthly_schedules(year, month)
        print(f"[Scheduler] {year}년 {month}월 스케줄 자동생성 완료: {count}건")
    except Exception as e:
        print(f"[Scheduler] 스케줄 생성 오류: {e}")
