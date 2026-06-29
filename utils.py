import re
import calendar
from datetime import datetime, date, timedelta
from db import get_db


# ─────────────────────────────────────────────
# PK ID 생성 유틸
# ─────────────────────────────────────────────

def generate_id(table_name, prefix):
    """테이블명과 접두사로 다음 ID 생성
    단순 연속번호 방식: V1, E1, A1, R1, CA1, CS1, CT1, HO1, P1, PD1, B1, BD1, AF1
    """
    db = get_db()
    result = db.execute(
        f"SELECT MAX(CAST(SUBSTR({get_pk_column(table_name)}, LENGTH(?) + 1) AS INTEGER)) as max_num FROM {table_name} WHERE {get_pk_column(table_name)} LIKE ?",
        (prefix, f'{prefix}%')
    ).fetchone()
    max_num = result[0] if result[0] else 0
    return f"{prefix}{max_num + 1}"


def generate_schedule_id(year, month):
    """스케줄 ID 생성: S + 연도2자리 + 월2자리 + 순번4자리 (예: S26050001)"""
    db = get_db()
    prefix = f"S{str(year)[-2:]}{str(month).zfill(2)}"
    result = db.execute(
        f"SELECT MAX(CAST(SUBSTR(schedule_id, LENGTH(?) + 1) AS INTEGER)) as max_num FROM Schedules WHERE schedule_id LIKE ?",
        (prefix, f'{prefix}%')
    ).fetchone()
    max_num = result[0] if result[0] else 0
    return f"{prefix}{str(max_num + 1).zfill(4)}"


def get_pk_column(table_name):
    """테이블별 PK 컬럼명 반환"""
    pk_map = {
        'Clients': 'client_id',
        'Staff': 'staff_id',
        'Schedules': 'schedule_id',
        'Attendance': 'attendance_id',
        'Expenses': 'expense_id',
        'Contract_History_Amount': 'history_id',
        'Contract_History_Schedule': 'history_id',
        'Contract_History_Staff': 'history_id',
        'Holiday': 'holiday_id',
        'Payroll': 'payroll_id',
        'Payroll_Detail': 'detail_id',
        'Billing': 'billing_id',
        'Billing_Detail': 'detail_id',
        'Accounting_Freelancer': 'acc_id',
    }
    return pk_map.get(table_name, 'id')


# ─────────────────────────────────────────────
# 계약 변경 이력 조회 (4.1)
# ─────────────────────────────────────────────

def get_effective_contract(client_id, target_date):
    """특정 날짜 기준으로 유효한 계약 정보 조회 (이력 테이블 반영)"""
    db = get_db()
    client = db.execute("SELECT * FROM Clients WHERE client_id = ?", (client_id,)).fetchone()
    if not client:
        return None

    result = {
        'client_id': client['client_id'],
        'client_name': client['client_name'],
        'contract_amount': client['contract_amount'],
        'staff_pay_amount': client['staff_pay_amount'],
        'days_of_week': client['days_of_week'],
        'week_condition': client['week_condition'],
        'staff_id': client['default_staff_id'],
        'burden_type': client['burden_type'],
        'contract_type': client['contract_type'],
        'holiday_condition': client['holiday_condition'],
        'contract_start_date': client['contract_start_date'],
        'termination_date': client['termination_date'],
    }

    # 금액 변경 이력
    if client['amount_change_date']:
        row = db.execute("""
            SELECT contract_amount, staff_pay_amount
            FROM Contract_History_Amount
            WHERE client_id = ? AND change_date <= ?
            ORDER BY change_date DESC LIMIT 1
        """, (client_id, target_date)).fetchone()
        if row:
            result['contract_amount'] = row['contract_amount']
            result['staff_pay_amount'] = row['staff_pay_amount']

    # 요일·주기 변경 이력
    if client['schedule_change_date']:
        row = db.execute("""
            SELECT days_of_week, week_condition
            FROM Contract_History_Schedule
            WHERE client_id = ? AND change_date <= ?
            ORDER BY change_date DESC LIMIT 1
        """, (client_id, target_date)).fetchone()
        if row:
            result['days_of_week'] = row['days_of_week']
            result['week_condition'] = row['week_condition']

    # 담당직원 변경 이력
    if client['staff_change_date']:
        row = db.execute("""
            SELECT staff_id
            FROM Contract_History_Staff
            WHERE client_id = ? AND change_date <= ?
            ORDER BY change_date DESC LIMIT 1
        """, (client_id, target_date)).fetchone()
        if row:
            result['staff_id'] = row['staff_id']

    return result


# ─────────────────────────────────────────────
# 스케줄 자동생성 로직 (4.2)
# ─────────────────────────────────────────────

DAY_MAP = {'MON': 0, 'TUE': 1, 'WED': 2, 'THU': 3, 'FRI': 4, 'SAT': 5, 'SUN': 6}
WEEK_CONDITION_MAP = {'매주': 'all', '1·3주': 'odd', '2·4주': 'even'}


def get_week_number(target_date, first_day_of_week_in_month):
    """해당 월에서 방문 요일 기준으로 주차 번호 반환 (1, 2, 3, 4, 5)"""
    diff = (target_date - first_day_of_week_in_month).days
    return (diff // 7) + 1


def generate_monthly_schedules(year, month):
    """월별 스케줄 자동생성 (수동/자동 공통)"""
    db = get_db()

    # ① 활성 계약 조회
    month_start = date(year, month, 1)
    month_end = date(year, month, calendar.monthrange(year, month)[1])

    clients = db.execute("""
        SELECT * FROM Clients
        WHERE contract_start_date IS NOT NULL
          AND (termination_date IS NULL OR termination_date >= ?)
    """, (month_end.isoformat(),)).fetchall()

    schedules_created = 0

    for client in clients:
        # 계약 시작일이 이번 달 이후면 스킵
        start_date = date.fromisoformat(client['contract_start_date'])
        if start_date > month_end:
            continue

        # 계약 종료일 (해당 월 중간 종료 시 그 이후 일정 생성 방지)
        term_date = None
        if client['termination_date']:
            term_date = date.fromisoformat(client['termination_date'])

        # 4.1 유효 계약 정보 조회
        effective = get_effective_contract(client['client_id'], month_start.isoformat())
        if not effective:
            continue

        days_of_week = effective['days_of_week'].split(',') if effective['days_of_week'] else []
        week_condition = effective['week_condition']
        holiday_condition = effective['holiday_condition']
        staff_id = effective['staff_id']

        if not days_of_week or not week_condition:
            continue

        week_mode = WEEK_CONDITION_MAP.get(week_condition, 'all')

        # ② 방문 예정일 산출
        for dow_str in days_of_week:
            dow = DAY_MAP.get(dow_str.strip())
            if dow is None:
                continue

            # 해당 월의 첫 번째 해당 요일 찾기
            first_dow_date = month_start
            while first_dow_date.weekday() != dow:
                first_dow_date += timedelta(days=1)

            # 각 주차별 날짜 생성
            current = first_dow_date
            while current <= month_end:
                # 종료일 이후 일정은 생성하지 않음
                if term_date and current > term_date:
                    break

                week_num = get_week_number(current, first_dow_date)

                # 주차 조건 필터
                include = False
                if week_mode == 'all':
                    include = True
                elif week_mode == 'odd' and week_num % 2 == 1:
                    include = True
                elif week_mode == 'even' and week_num % 2 == 0:
                    include = True

                if include:
                    # ③ 휴일 조회
                    holiday = db.execute("""
                        SELECT * FROM Holiday
                        WHERE date = ?
                          AND (client_id IS NULL OR client_id = ?)
                    """, (current.isoformat(), client['client_id'])).fetchone()

                    if holiday:
                        if holiday['holiday_condition'] == '대체':
                            # 대체: next_work_date로 이동
                            if holiday['next_work_date']:
                                replacement_date = date.fromisoformat(holiday['next_work_date'])
                                # 대체 근무일이 계약 종료일 이전인 경우만 생성
                                if (not term_date) or replacement_date <= term_date:
                                    _insert_schedule(db, year, month, client['client_id'],
                                                     replacement_date, staff_id)
                                    schedules_created += 1
                            # holiday_condition = 근무 → 정상 유지 (아래로 진행)
                        elif holiday['holiday_condition'] == '휴무':
                            # 휴무: 스케줄 미생성
                            current += timedelta(days=7)
                            continue
                        # '근무'이면 정상 스케줄 생성 (아래로 진행)

                    # 기본 스케줄 생성
                    _insert_schedule(db, year, month, client['client_id'], current, staff_id)
                    schedules_created += 1

                current += timedelta(days=7)

    db.commit()
    return schedules_created


def _insert_schedule(db, year, month, client_id, visit_date, staff_id):
    """중복 체크 후 스케줄 INSERT"""
    date_str = visit_date.isoformat()
    existing = db.execute(
        "SELECT schedule_id FROM Schedules WHERE client_id = ? AND date = ?",
        (client_id, date_str)
    ).fetchone()
    if existing:
        return  # 이미 존재

    schedule_id = generate_schedule_id(year, month)
    db.execute(
        "INSERT INTO Schedules (schedule_id, client_id, date, assigned_staff_id, memo) VALUES (?, ?, ?, ?, '')",
        (schedule_id, client_id, date_str, staff_id)
    )


# ─────────────────────────────────────────────
# 계약일수 계산 (4.3)
# ─────────────────────────────────────────────

def count_scheduled_days(client_id, year, month):
    """해당 월의 계약된 방문 예정일 수 반환 (Schedules 기준)"""
    month_start = f"{year}-{str(month).zfill(2)}-01"
    month_end = f"{year}-{str(month).zfill(2)}-{calendar.monthrange(year, month)[1]}"
    db = get_db()
    result = db.execute(
        "SELECT COUNT(*) as cnt FROM Schedules WHERE client_id = ? AND date >= ? AND date <= ?",
        (client_id, month_start, month_end)
    ).fetchone()
    return result['cnt']


def count_visit_days(client_id, year, month):
    """해당 월의 실제 출근일 수 반환 (Attendance 기준, status=출근)
    중복 출근(동일 날짜 복수 직원)은 1일로 집계 (청구용 = distinct date)"""
    month_start = f"{year}-{str(month).zfill(2)}-01"
    month_end = f"{year}-{str(month).zfill(2)}-{calendar.monthrange(year, month)[1]}"
    db = get_db()
    result = db.execute(
        "SELECT COUNT(DISTINCT date) as cnt FROM Attendance WHERE client_id = ? AND date >= ? AND date <= ? AND status = '출근'",
        (client_id, month_start, month_end)
    ).fetchone()
    return result['cnt']


# ─────────────────────────────────────────────
# 청구/지급 계산 (4.4)
# ─────────────────────────────────────────────

def calculate_billing_amount(client_id, year, month):
    """거래처별 청구 금액 계산"""
    effective = get_effective_contract(client_id, f"{year}-{str(month).zfill(2)}-01")
    if not effective:
        return 0

    contract_type = effective['contract_type']
    contract_amount = effective['contract_amount']
    scheduled_count = count_scheduled_days(client_id, year, month)
    visit_count = count_visit_days(client_id, year, month)

    if scheduled_count == 0:
        return 0

    if contract_type == '단가형':
        return contract_amount * visit_count
    elif contract_type == '공제형':
        return contract_amount // scheduled_count * (scheduled_count - visit_count) if scheduled_count > visit_count else contract_amount
    else:  # 고정형
        return contract_amount // scheduled_count * visit_count


def calculate_staff_pay(client_id, year, month):
    """직원별 지급 금액 계산"""
    effective = get_effective_contract(client_id, f"{year}-{str(month).zfill(2)}-01")
    if not effective:
        return 0

    contract_type = effective['contract_type']
    staff_pay_amount = effective['staff_pay_amount']
    scheduled_count = count_scheduled_days(client_id, year, month)
    visit_count = count_visit_days(client_id, year, month)

    if scheduled_count == 0:
        return 0

    if contract_type == '단가형':
        return staff_pay_amount * visit_count
    elif contract_type == '공제형':
        return staff_pay_amount // scheduled_count * (scheduled_count - visit_count) if scheduled_count > visit_count else staff_pay_amount
    else:  # 고정형
        return staff_pay_amount // scheduled_count * visit_count


# ─────────────────────────────────────────────
# 1/n 급여 배분 (4.5)
# ─────────────────────────────────────────────

def get_staff_count_for_date(date_str, client_id):
    """특정 날짜·거래처의 출근 인원 수 반환"""
    db = get_db()
    result = db.execute(
        "SELECT COUNT(*) as cnt FROM Attendance WHERE date = ? AND client_id = ? AND status = '출근'",
        (date_str, client_id)
    ).fetchone()
    return result['cnt']


def get_visit_count_with_sharing(staff_id, client_id, year, month):
    """1/n 배분이 반영된 출근일수 반환"""
    month_start = f"{year}-{str(month).zfill(2)}-01"
    month_end = f"{year}-{str(month).zfill(2)}-{calendar.monthrange(year, month)[1]}"
    db = get_db()
    rows = db.execute(
        "SELECT date FROM Attendance WHERE staff_id = ? AND client_id = ? AND date >= ? AND date <= ? AND status = '출근'",
        (staff_id, client_id, month_start, month_end)
    ).fetchall()
    total = 0.0
    for row in rows:
        count = get_staff_count_for_date(row['date'], client_id)
        total += 1.0 / count if count > 0 else 0
    return total


# ─────────────────────────────────────────────
# 경비 집계 (4.7)
# ─────────────────────────────────────────────

def get_expense_sum_by_burden(client_id, year, month, burden_type):
    """거래처·월별 부담유형별 경비 합계"""
    month_prefix = f"{year}-{str(month).zfill(2)}"
    db = get_db()
    result = db.execute("""
        SELECT COALESCE(SUM(amount), 0) as total
        FROM Expenses
        WHERE client_id = ? AND submit_month = ? AND burden_type = ?
    """, (client_id, month_prefix, burden_type)).fetchone()
    return result['total']


def get_expense_sum_all(client_id, year, month):
    """거래처·월별 전체 경비 합계 (burden_type 무관)"""
    month_prefix = f"{year}-{str(month).zfill(2)}"
    db = get_db()
    result = db.execute("""
        SELECT COALESCE(SUM(amount), 0) as total
        FROM Expenses
        WHERE client_id = ? AND submit_month = ?
    """, (client_id, month_prefix)).fetchone()
    return result['total']


# ─────────────────────────────────────────────
# 기타 유틸
# ─────────────────────────────────────────────

def get_current_month():
    """현재 연도-월 반환 (YYYY-MM)"""
    return datetime.now().strftime('%Y-%m')


def get_today():
    """오늘 날짜 반환 (YYYY-MM-DD)"""
    return date.today().isoformat()


def format_number(num):
    """숫자를 천 단위 콤마 포맷"""
    if num is None:
        return '0'
    return f"{int(num):,}"
