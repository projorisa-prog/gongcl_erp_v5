"""공간클리닉 ERP V5 - Flask 메인 애플리케이션"""
import os
import calendar
from datetime import datetime, date, timedelta
from flask import Flask, render_template, request, redirect, url_for, jsonify, flash

from config import SECRET_KEY, PORT
from db import get_db, close_db, query_db, execute_db
from utils import (
    generate_id, generate_schedule_id, get_effective_contract,
    generate_monthly_schedules, count_scheduled_days, count_visit_days,
    calculate_billing_amount, calculate_staff_pay,
    get_staff_count_for_date, get_visit_count_with_sharing,
    get_expense_sum_by_burden, get_expense_sum_all,
    get_current_month, get_today,
)
from init_db import init_database

# ─────────────────────────────────────────────
# Flask 앱 생성
# ─────────────────────────────────────────────
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__)
app.config['SECRET_KEY'] = SECRET_KEY
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB (영수증 이미지)

app.teardown_appcontext(close_db)

# DB 초기화
init_database()


# APScheduler 시작 (앱 컨텍스트 내에서)
try:
    from scheduler import create_scheduler
    create_scheduler(app)
except Exception as e:
    print(f"[WARN] APScheduler 시작 실패 (수동 실행만 가능): {e}")


# ─────────────────────────────────────────────
# 공통 헬퍼
# ─────────────────────────────────────────────

def get_all_clients():
    db = get_db()
    return [dict(r) for r in db.execute("SELECT * FROM Clients ORDER BY client_name").fetchall()]


def get_all_staff(active_only=False):
    db = get_db()
    if active_only:
        return [dict(r) for r in db.execute(
            "SELECT * FROM Staff WHERE separation_date IS NULL OR separation_date >= date('now') ORDER BY staff_name"
        ).fetchall()]
    return [dict(r) for r in db.execute("SELECT * FROM Staff ORDER BY staff_name").fetchall()]


def parse_month(month_str):
    """YYYY-MM 문자열을 (year, month) 정수로 변환"""
    if not month_str:
        return datetime.now().year, datetime.now().month
    year, month = month_str.split('-')
    return int(year), int(month)


# Jinja 필터
@app.template_filter('comma')
def comma_filter(value):
    try:
        return "{:,}".format(int(value))
    except (ValueError, TypeError):
        return str(value) if value else '-'


# Jinja 글로벌 (min/max 함수 템플릿에서 사용)
@app.context_processor
def inject_globals():
    return {'min': min, 'max': max}


# ═══════════════════════════════════════════════════════════
# 대시보드
# ═══════════════════════════════════════════════════════════
@app.route('/')
def dashboard():
    from collections import defaultdict
    db = get_db()
    today_str = get_today()
    year, month = datetime.now().year, datetime.now().month

    # 날짜 이동 파라미터 (화살표로 이동)
    view_date_str = request.args.get('date', today_str)
    try:
        view_date = date.fromisoformat(view_date_str)
    except (ValueError, TypeError):
        view_date = date.today()
        view_date_str = view_date.isoformat()
    prev_date = (view_date - timedelta(days=1)).isoformat()
    next_date = (view_date + timedelta(days=1)).isoformat()
    is_today = (view_date_str == today_str)

    # ① 예상 매출: 당월 활성 거래처 계약금액 합산
    expected_revenue = db.execute("""
        SELECT COALESCE(SUM(contract_amount), 0) as total FROM Clients
        WHERE contract_start_date IS NOT NULL
          AND (termination_date IS NULL OR termination_date >= ?)
    """, (today_str,)).fetchone()['total']

    # ② 실제 누적 매출: Billing 확정 금액 합산
    actual_revenue = db.execute(
        "SELECT COALESCE(SUM(total_amount), 0) as total FROM Billing WHERE is_confirmed = 1"
    ).fetchone()['total']

    # ③ 목표 지급 총액: Staff.target_monthly_pay 전체 합산
    target_pay_total = db.execute(
        "SELECT COALESCE(SUM(target_monthly_pay), 0) as total FROM Staff WHERE separation_date IS NULL OR separation_date >= date('now')"
    ).fetchone()['total']

    # ④ 실제 누적 지급: Payroll 확정 금액 합산
    actual_pay = db.execute(
        "SELECT COALESCE(SUM(final_amount), 0) as total FROM Payroll WHERE is_confirmed = 1"
    ).fetchone()['total']

    expected_profit = expected_revenue - actual_pay

    # 해당 날짜 일정 + 출근 상태
    day_schedules = [dict(r) for r in db.execute("""
        SELECT s.schedule_id, s.date, s.client_id, s.assigned_staff_id as staff_id,
               c.client_name, st.staff_name,
               (SELECT a.status FROM Attendance a WHERE a.schedule_id = s.schedule_id) as attendance_status
        FROM Schedules s
        LEFT JOIN Clients c ON s.client_id = c.client_id
        LEFT JOIN Staff st ON s.assigned_staff_id = st.staff_id
        WHERE s.date = ?
        ORDER BY st.staff_name, c.client_name
    """, (view_date_str,)).fetchall()]

    # 직원별로 그룹화
    staff_groups = defaultdict(lambda: {'staff_name': '', 'staff_id': '', 'schedules': [], 'all_recorded': True})
    for s in day_schedules:
        sid = s['staff_id'] or '_none'
        grp = staff_groups[sid]
        grp['staff_id'] = s['staff_id'] or ''
        grp['staff_name'] = s['staff_name'] or '미배정'
        grp['schedules'].append(s)
        if not s['attendance_status']:
            grp['all_recorded'] = False

    # 정렬된 리스트로 변환
    staff_group_list = sorted(staff_groups.values(), key=lambda x: x['staff_name'])

    # 해당 날짜 전체 출근 기록 수
    total_schedules = len(day_schedules)
    recorded_count = sum(1 for s in day_schedules if s['attendance_status'])

    # 직원별 지급 통제창 (당월 누적)
    staff_payroll = [dict(r) for r in db.execute("""
        SELECT st.staff_id, st.staff_name, st.employment_type,
               st.target_monthly_pay as target,
               COALESCE(SUM(p.final_amount), 0) as cumulative
        FROM Staff st
        LEFT JOIN Payroll p ON st.staff_id = p.staff_id AND p.pay_month = ?
        WHERE st.separation_date IS NULL OR st.separation_date >= date('now')
        GROUP BY st.staff_id
        ORDER BY st.staff_name
    """, (f"{year}-{str(month).zfill(2)}",)).fetchall()]

    return render_template('dashboard.html',
                           expected_revenue=expected_revenue,
                           actual_revenue=actual_revenue,
                           target_pay_total=target_pay_total,
                           actual_pay=actual_pay,
                           expected_profit=expected_profit,
                           staff_group_list=staff_group_list,
                           view_date=view_date_str,
                           prev_date=prev_date,
                           next_date=next_date,
                           is_today=is_today,
                           today=today_str,
                           total_schedules=total_schedules,
                           recorded_count=recorded_count,
                           staff_payroll=staff_payroll)


@app.route('/quick-attendance/<schedule_id>', methods=['POST'])
def quick_attendance(schedule_id):
    """대시보드 [출근기록] 버튼 → 즉시 Attendance INSERT"""
    db = get_db()
    sched = db.execute("SELECT * FROM Schedules WHERE schedule_id = ?", (schedule_id,)).fetchone()
    if not sched:
        return "일정을 찾을 수 없습니다", 404

    # 중복 출근 체크
    existing = db.execute(
        "SELECT attendance_id FROM Attendance WHERE schedule_id = ?", (schedule_id,)
    ).fetchone()
    if existing:
        return "이미 출근 기록이 있습니다", 400

    attendance_id = generate_id('Attendance', 'A')
    db.execute(
        "INSERT INTO Attendance (attendance_id, schedule_id, date, client_id, staff_id, status) VALUES (?, ?, ?, ?, ?, '출근')",
        (attendance_id, schedule_id, sched['date'], sched['client_id'], sched['assigned_staff_id'])
    )
    db.commit()

    # 해당 날짜의 전체 일정 다시 조회
    from collections import defaultdict
    day_schedules = [dict(r) for r in db.execute("""
        SELECT s.schedule_id, s.date, s.client_id, s.assigned_staff_id as staff_id,
               c.client_name, st.staff_name,
               (SELECT a.status FROM Attendance a WHERE a.schedule_id = s.schedule_id) as attendance_status
        FROM Schedules s
        LEFT JOIN Clients c ON s.client_id = c.client_id
        LEFT JOIN Staff st ON s.assigned_staff_id = st.staff_id
        WHERE s.date = ?
        ORDER BY st.staff_name, c.client_name
    """, (sched['date'],)).fetchall()]

    staff_groups = defaultdict(lambda: {'staff_name': '', 'staff_id': '', 'schedules': [], 'all_recorded': True})
    for s in day_schedules:
        sid = s['staff_id'] or '_none'
        grp = staff_groups[sid]
        grp['staff_id'] = s['staff_id'] or ''
        grp['staff_name'] = s['staff_name'] or '미배정'
        grp['schedules'].append(s)
        if not s['attendance_status']:
            grp['all_recorded'] = False
    staff_group_list = sorted(staff_groups.values(), key=lambda x: x['staff_name'])
    total_schedules = len(day_schedules)
    recorded_count = sum(1 for s in day_schedules if s['attendance_status'])

    return render_template('_dashboard_schedules.html',
                           staff_group_list=staff_group_list,
                           view_date=sched['date'],
                           prev_date=(date.fromisoformat(sched['date']) - timedelta(days=1)).isoformat(),
                           next_date=(date.fromisoformat(sched['date']) + timedelta(days=1)).isoformat(),
                           is_today=(sched['date'] == date.today().isoformat()),
                           total_schedules=total_schedules,
                           recorded_count=recorded_count)


@app.route('/quick-attendance-all', methods=['POST'])
def quick_attendance_all():
    """대시보드 [전체 출근기록] 버튼 → 해당 날짜 미처리 일정 전체 INSERT"""
    from collections import defaultdict
    db = get_db()
    view_date_str = request.args.get('date', get_today())

    # 해당 날짜 미처리 일정 조회
    unrecorded = db.execute("""
        SELECT s.schedule_id, s.date, s.client_id, s.assigned_staff_id
        FROM Schedules s
        LEFT JOIN Attendance a ON s.schedule_id = a.schedule_id
        WHERE s.date = ? AND a.attendance_id IS NULL
    """, (view_date_str,)).fetchall()

    count = 0
    for row in unrecorded:
        attendance_id = generate_id('Attendance', 'A')
        db.execute(
            "INSERT INTO Attendance (attendance_id, schedule_id, date, client_id, staff_id, status) VALUES (?, ?, ?, ?, ?, '출근')",
            (attendance_id, row['schedule_id'], row['date'], row['client_id'], row['assigned_staff_id'])
        )
        count += 1
    db.commit()

    # 업데이트된 일정 다시 조회
    day_schedules = [dict(r) for r in db.execute("""
        SELECT s.schedule_id, s.date, s.client_id, s.assigned_staff_id as staff_id,
               c.client_name, st.staff_name,
               (SELECT a.status FROM Attendance a WHERE a.schedule_id = s.schedule_id) as attendance_status
        FROM Schedules s
        LEFT JOIN Clients c ON s.client_id = c.client_id
        LEFT JOIN Staff st ON s.assigned_staff_id = st.staff_id
        WHERE s.date = ?
        ORDER BY st.staff_name, c.client_name
    """, (view_date_str,)).fetchall()]

    staff_groups = defaultdict(lambda: {'staff_name': '', 'staff_id': '', 'schedules': [], 'all_recorded': True})
    for s in day_schedules:
        sid = s['staff_id'] or '_none'
        grp = staff_groups[sid]
        grp['staff_id'] = s['staff_id'] or ''
        grp['staff_name'] = s['staff_name'] or '미배정'
        grp['schedules'].append(s)
        if not s['attendance_status']:
            grp['all_recorded'] = False
    staff_group_list = sorted(staff_groups.values(), key=lambda x: x['staff_name'])
    total_schedules = len(day_schedules)
    recorded_count = sum(1 for s in day_schedules if s['attendance_status'])

    return render_template('_dashboard_schedules.html',
                           staff_group_list=staff_group_list,
                           view_date=view_date_str,
                           prev_date=(date.fromisoformat(view_date_str) - timedelta(days=1)).isoformat(),
                           next_date=(date.fromisoformat(view_date_str) + timedelta(days=1)).isoformat(),
                           is_today=(view_date_str == date.today().isoformat()),
                           total_schedules=total_schedules,
                           recorded_count=recorded_count)


# ═══════════════════════════════════════════════════════════
# 거래처 (Clients)
# ═══════════════════════════════════════════════════════════
@app.route('/clients')
def clients():
    db = get_db()
    sql = "SELECT * FROM Clients WHERE 1=1"
    params = []
    client_type = request.args.get('client_type')
    search = request.args.get('search')
    if client_type:
        sql += " AND client_type = ?"
        params.append(client_type)
    if search:
        sql += " AND client_name LIKE ?"
        params.append(f"%{search}%")
    sql += " ORDER BY client_name"
    rows = [dict(r) for r in db.execute(sql, params).fetchall()]

    client_types = [r[0] for r in db.execute(
        "SELECT DISTINCT client_type FROM Clients WHERE client_type IS NOT NULL ORDER BY client_type"
    ).fetchall()]

    return render_template('clients/list.html', clients=rows, client_types=client_types)


@app.route('/clients/form')
@app.route('/clients/form/<client_id>')
def client_form(client_id=None):
    db = get_db()
    client = None
    if client_id:
        client = dict(db.execute("SELECT * FROM Clients WHERE client_id = ?", (client_id,)).fetchone())
    staff_list = get_all_staff()
    return render_template('clients/form.html', client=client, staff_list=staff_list, wide=True)


@app.route('/clients/form', methods=['POST'])
@app.route('/clients/form/<client_id>', methods=['POST'])
def client_form_submit(client_id=None):
    db = get_db()
    f = request.form
    if client_id:
        db.execute("""
            UPDATE Clients SET client_type=?, client_name=?, days_of_week=?, week_condition=?,
                holiday_condition=?, contract_type=?, default_staff_id=?, contract_amount=?,
                staff_pay_amount=?, burden_type=?, contract_start_date=?, termination_date=?,
                address=?, bill_date=?
            WHERE client_id=?
        """, (f['client_type'], f['client_name'], f.get('days_of_week'), f.get('week_condition'),
              f.get('holiday_condition'), f.get('contract_type'), f.get('default_staff_id') or None,
              f.get('contract_amount') or None, f.get('staff_pay_amount') or None, f.get('burden_type'),
              f.get('contract_start_date') or None, f.get('termination_date') or None,
              f.get('address'), f.get('bill_date'), client_id))
    else:
        new_id = generate_id('Clients', 'V')
        db.execute("""
            INSERT INTO Clients (client_id, client_type, client_name, days_of_week, week_condition,
                holiday_condition, contract_type, default_staff_id, contract_amount, staff_pay_amount,
                burden_type, contract_start_date, termination_date, address, bill_date,
                amount_change_date, schedule_change_date, staff_change_date)
            VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL)
        """, (new_id, f['client_type'], f['client_name'], f.get('days_of_week'), f.get('week_condition'),
              f.get('holiday_condition'), f.get('contract_type'), f.get('default_staff_id') or None,
              f.get('contract_amount') or None, f.get('staff_pay_amount') or None, f.get('burden_type'),
              f.get('contract_start_date') or None, f.get('termination_date') or None,
              f.get('address'), f.get('bill_date')))
    db.commit()
    return '<script>closeModal(); location.reload();</script>'


@app.route('/clients/delete', methods=['POST'])
def clients_delete():
    db = get_db()
    ids = request.get_json().get('ids', [])
    for cid in ids:
        db.execute("DELETE FROM Clients WHERE client_id = ?", (cid,))
    db.commit()
    return jsonify({'success': True, 'count': len(ids)})


# ═══════════════════════════════════════════════════════════
# 직원 (Staff)
# ═══════════════════════════════════════════════════════════
@app.route('/staff')
def staff():
    db = get_db()
    sql = "SELECT * FROM Staff WHERE 1=1"
    params = []
    employment_type = request.args.get('employment_type')
    search = request.args.get('search')
    if employment_type:
        sql += " AND employment_type = ?"
        params.append(employment_type)
    if search:
        sql += " AND staff_name LIKE ?"
        params.append(f"%{search}%")
    sql += " ORDER BY staff_name"
    rows = [dict(r) for r in db.execute(sql, params).fetchall()]
    return render_template('staff/list.html', staff=rows)


@app.route('/staff/form')
@app.route('/staff/form/<staff_id>')
def staff_form(staff_id=None):
    db = get_db()
    s = None
    if staff_id:
        s = dict(db.execute("SELECT * FROM Staff WHERE staff_id = ?", (staff_id,)).fetchone())
    return render_template('staff/form.html', staff=s)


@app.route('/staff/form', methods=['POST'])
@app.route('/staff/form/<staff_id>', methods=['POST'])
def staff_form_submit(staff_id=None):
    db = get_db()
    f = request.form
    if staff_id:
        db.execute("""
            UPDATE Staff SET staff_name=?, employment_type=?, resident_number=?, bank_name=?,
                account_number=?, hiring_date=?, separation_date=?, target_monthly_pay=?
            WHERE staff_id=?
        """, (f['staff_name'], f.get('employment_type'), f.get('resident_number'),
              f.get('bank_name'), f.get('account_number'), f.get('hiring_date') or None,
              f.get('separation_date') or None, f.get('target_monthly_pay') or 0, staff_id))
    else:
        new_id = generate_id('Staff', 'E')
        db.execute("""
            INSERT INTO Staff (staff_id, staff_name, employment_type, resident_number, bank_name,
                account_number, hiring_date, separation_date, target_monthly_pay)
            VALUES (?,?,?,?,?,?,?,?,?)
        """, (new_id, f['staff_name'], f.get('employment_type'), f.get('resident_number'),
              f.get('bank_name'), f.get('account_number'), f.get('hiring_date') or None,
              f.get('separation_date') or None, f.get('target_monthly_pay') or 0))
    db.commit()
    return '<script>closeModal(); location.reload();</script>'


@app.route('/staff/delete', methods=['POST'])
def staff_delete():
    db = get_db()
    ids = request.get_json().get('ids', [])
    for sid in ids:
        db.execute("DELETE FROM Staff WHERE staff_id = ?", (sid,))
    db.commit()
    return jsonify({'success': True, 'count': len(ids)})


# ═══════════════════════════════════════════════════════════
# 일정 (Schedules)
# ═══════════════════════════════════════════════════════════
@app.route('/schedules')
def schedules():
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    year, month = parse_month(month_str)
    month_start = f"{year}-{str(month).zfill(2)}-01"
    month_end = f"{year}-{str(month).zfill(2)}-{calendar.monthrange(year, month)[1]}"

    sql = """
        SELECT s.*, c.client_name, st.staff_name
        FROM Schedules s
        LEFT JOIN Clients c ON s.client_id = c.client_id
        LEFT JOIN Staff st ON s.assigned_staff_id = st.staff_id
        WHERE s.date >= ? AND s.date <= ?
    """
    params = [month_start, month_end]

    client_id = request.args.get('client_id')
    staff_id = request.args.get('staff_id')
    if client_id:
        sql += " AND s.client_id = ?"
        params.append(client_id)
    if staff_id:
        sql += " AND s.assigned_staff_id = ?"
        params.append(staff_id)
    sql += " ORDER BY s.date, s.client_id"

    rows = [dict(r) for r in db.execute(sql, params).fetchall()]
    return render_template('schedules/list.html',
                           schedules=rows, current_month=month_str,
                           client_list=get_all_clients(), staff_list=get_all_staff())


@app.route('/schedules/generate', methods=['POST'])
def schedule_generate():
    """월별 스케줄 자동생성 (수동)"""
    year = int(request.args.get('year', datetime.now().year))
    month = int(request.args.get('month', datetime.now().month + 1))
    try:
        count = generate_monthly_schedules(year, month)
        return jsonify({'success': True, 'count': count})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)}), 500


@app.route('/schedules/form')
@app.route('/schedules/form/<schedule_id>')
def schedule_form(schedule_id=None):
    db = get_db()
    s = None
    if schedule_id:
        s = dict(db.execute("SELECT * FROM Schedules WHERE schedule_id = ?", (schedule_id,)).fetchone())
    return render_template('schedules/form.html', schedule=s,
                           client_list=get_all_clients(), staff_list=get_all_staff())


@app.route('/schedules/form', methods=['POST'])
@app.route('/schedules/form/<schedule_id>', methods=['POST'])
def schedule_form_submit(schedule_id=None):
    db = get_db()
    f = request.form
    if schedule_id:
        db.execute("""
            UPDATE Schedules SET client_id=?, date=?, assigned_staff_id=?, memo=?
            WHERE schedule_id=?
        """, (f['client_id'], f['date'], f.get('assigned_staff_id') or None, f.get('memo'), schedule_id))
    else:
        year, month = parse_month(f['date'][:7])
        new_id = generate_schedule_id(year, month)
        db.execute("""
            INSERT INTO Schedules (schedule_id, client_id, date, assigned_staff_id, memo)
            VALUES (?,?,?,?,?)
        """, (new_id, f['client_id'], f['date'], f.get('assigned_staff_id') or None, f.get('memo')))
    db.commit()
    return '<script>closeModal(); location.reload();</script>'


@app.route('/schedules/delete', methods=['POST'])
def schedules_delete():
    db = get_db()
    ids = request.get_json().get('ids', [])
    for sid in ids:
        db.execute("DELETE FROM Schedules WHERE schedule_id = ?", (sid,))
    db.commit()
    return jsonify({'success': True, 'count': len(ids)})


# ═══════════════════════════════════════════════════════════
# 출근 (Attendance)
# ═══════════════════════════════════════════════════════════
@app.route('/attendance')
def attendance():
    db = get_db()
    today_str = get_today()
    start_date = request.args.get('start_date', (date.today().replace(day=1)).isoformat())
    end_date = request.args.get('end_date', today_str)

    sql = """
        SELECT a.*, c.client_name, st.staff_name
        FROM Attendance a
        LEFT JOIN Clients c ON a.client_id = c.client_id
        LEFT JOIN Staff st ON a.staff_id = st.staff_id
        WHERE a.date >= ? AND a.date <= ?
    """
    params = [start_date, end_date]

    staff_id = request.args.get('staff_id')
    client_id = request.args.get('client_id')
    if staff_id:
        sql += " AND a.staff_id = ?"
        params.append(staff_id)
    if client_id:
        sql += " AND a.client_id = ?"
        params.append(client_id)
    sql += " ORDER BY a.date DESC, a.client_id"

    rows = [dict(r) for r in db.execute(sql, params).fetchall()]
    return render_template('attendance/list.html',
                           attendance=rows, start_date=start_date, end_date=end_date,
                           client_list=get_all_clients(), staff_list=get_all_staff())


@app.route('/attendance/form')
@app.route('/attendance/form/<attendance_id>')
def attendance_form(attendance_id=None):
    db = get_db()
    a = None
    if attendance_id:
        a = dict(db.execute("SELECT * FROM Attendance WHERE attendance_id = ?", (attendance_id,)).fetchone())
    return render_template('attendance/form.html', att=a,
                           client_list=get_all_clients(), staff_list=get_all_staff(),
                           today=get_today())


@app.route('/attendance/form', methods=['POST'])
@app.route('/attendance/form/<attendance_id>', methods=['POST'])
def attendance_form_submit(attendance_id=None):
    db = get_db()
    f = request.form
    if attendance_id:
        db.execute("""
            UPDATE Attendance SET date=?, client_id=?, staff_id=?, status=?, schedule_id=?
            WHERE attendance_id=?
        """, (f['date'], f['client_id'], f['staff_id'], f.get('status', '출근'),
              f.get('schedule_id') or None, attendance_id))
    else:
        new_id = generate_id('Attendance', 'A')
        db.execute("""
            INSERT INTO Attendance (attendance_id, schedule_id, date, client_id, staff_id, status)
            VALUES (?,?,?,?,?,?)
        """, (new_id, f.get('schedule_id') or None, f['date'], f['client_id'], f['staff_id'],
              f.get('status', '출근')))
    db.commit()
    return '<script>closeModal(); location.reload();</script>'


@app.route('/attendance/delete', methods=['POST'])
def attendance_delete():
    db = get_db()
    ids = request.get_json().get('ids', [])
    for aid in ids:
        db.execute("DELETE FROM Attendance WHERE attendance_id = ?", (aid,))
    db.commit()
    return jsonify({'success': True, 'count': len(ids)})


# ═══════════════════════════════════════════════════════════
# 청구 (Billing)
# ═══════════════════════════════════════════════════════════
@app.route('/billing')
def billing():
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    year, month = parse_month(month_str)
    bill_month = f"{year}-{str(month).zfill(2)}"

    sql = """
        SELECT b.*, c.client_name, c.contract_type
        FROM Billing b
        LEFT JOIN Clients c ON b.client_id = c.client_id
        WHERE b.bill_month = ?
    """
    params = [bill_month]

    is_confirmed = request.args.get('is_confirmed')
    if is_confirmed != '' and is_confirmed is not None:
        sql += " AND b.is_confirmed = ?"
        params.append(int(is_confirmed))
    sql += " ORDER BY b.client_id"

    billings = [dict(r) for r in db.execute(sql, params).fetchall()]

    total_base = sum(b['base_amount'] or 0 for b in billings)
    total_expense = sum(b['expense_amount'] or 0 for b in billings)
    total_all = sum(b['total_amount'] or 0 for b in billings)

    return render_template('billing/list.html', billings=billings,
                           total_base=total_base, total_expense=total_expense, total_all=total_all)


@app.route('/billing/confirm', methods=['POST'])
def billing_confirm():
    """청구 확정: 미확정 거래처에 대해 Billing + Billing_Detail 스냅샷 생성"""
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    year, month = parse_month(month_str)
    bill_month = f"{year}-{str(month).zfill(2)}"

    # 당월 활성 거래처 중 미확정 건
    clients = [dict(r) for r in db.execute("""
        SELECT * FROM Clients
        WHERE contract_start_date IS NOT NULL
          AND contract_start_date <= ?
          AND (termination_date IS NULL OR termination_date >= ?)
    """, (f"{bill_month}-{calendar.monthrange(year, month)[1]}", f"{bill_month}-01")).fetchall()]

    created = 0
    for client in clients:
        # 이미 확정되어 있으면 스킵
        existing = db.execute(
            "SELECT billing_id FROM Billing WHERE client_id = ? AND bill_month = ? AND is_confirmed = 1",
            (client['client_id'], bill_month)
        ).fetchone()
        if existing:
            continue

        effective = get_effective_contract(client['client_id'], f"{bill_month}-01")
        if not effective:
            continue

        base_amount = calculate_billing_amount(client['client_id'], year, month)

        # 경비 집계
        expense_charge = get_expense_sum_by_burden(client['client_id'], year, month, '거래처청구')
        expense_vat = get_expense_sum_by_burden(client['client_id'], year, month, '부가세포함')

        burden_type = effective.get('burden_type')
        if burden_type == '부가세포함':
            expense_amount = get_expense_sum_all(client['client_id'], year, month)
            vat_amount = int((base_amount + expense_amount) * 0.1)
            total_amount = base_amount + expense_amount + vat_amount
        else:
            expense_amount = expense_charge
            vat_amount = 0
            total_amount = base_amount + expense_amount

        billing_id = generate_id('Billing', 'B')
        db.execute("""
            INSERT INTO Billing (billing_id, bill_month, client_id, client_name, base_amount,
                expense_amount, vat_amount, total_amount, is_confirmed, is_tax_invoiced, memo)
            VALUES (?,?,?,?,?,?,?,?,1,0,'')
        """, (billing_id, bill_month, client['client_id'], effective['client_name'],
              base_amount, expense_amount, vat_amount, total_amount))

        # Billing_Detail 스냅샷: 일자별 출근 내역
        month_start = f"{bill_month}-01"
        month_end = f"{bill_month}-{calendar.monthrange(year, month)[1]}"
        att_rows = db.execute("""
            SELECT date, status FROM Attendance
            WHERE client_id = ? AND date >= ? AND date <= ?
            ORDER BY date
        """, (client['client_id'], month_start, month_end)).fetchall()

        contract_amount = effective['contract_amount'] or 0
        scheduled_count = count_scheduled_days(client['client_id'], year, month)

        for att in att_rows:
            visit_count = 1 if att['status'] == '출근' else 0
            if scheduled_count > 0 and effective['contract_type'] != '단가형':
                base_per_day = contract_amount // scheduled_count
            else:
                base_per_day = contract_amount
            detail_id = generate_id('Billing_Detail', 'BD')
            db.execute("""
                INSERT INTO Billing_Detail (detail_id, billing_id, date, status, contract_amount,
                    scheduled_count, visit_count, base_amount, expense_amount, subtotal)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (detail_id, billing_id, att['date'], att['status'], contract_amount,
                  scheduled_count, visit_count, base_per_day if visit_count else 0,
                  0, base_per_day if visit_count else 0))
        created += 1

    db.commit()
    return jsonify({'success': True, 'message': f'{created}건의 청구가 확정되었습니다.'})


@app.route('/billing/<billing_id>')
def billing_detail(billing_id):
    db = get_db()
    billing = dict(db.execute("SELECT * FROM Billing WHERE billing_id = ?", (billing_id,)).fetchone())
    details = [dict(r) for r in db.execute(
        "SELECT * FROM Billing_Detail WHERE billing_id = ? ORDER BY date", (billing_id,)
    ).fetchall()]
    return render_template('billing/detail.html', billing=billing, details=details)


# ═══════════════════════════════════════════════════════════
# 급여 (Payroll)
# ═══════════════════════════════════════════════════════════
@app.route('/payroll')
def payroll():
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    year, month = parse_month(month_str)
    pay_month = f"{year}-{str(month).zfill(2)}"

    sql = """
        SELECT p.*, st.staff_name, st.employment_type
        FROM Payroll p
        LEFT JOIN Staff st ON p.staff_id = st.staff_id
        WHERE p.pay_month = ?
    """
    params = [pay_month]
    is_confirmed = request.args.get('is_confirmed')
    if is_confirmed != '' and is_confirmed is not None:
        sql += " AND p.is_confirmed = ?"
        params.append(int(is_confirmed))
    sql += " ORDER BY p.staff_id"

    payrolls = [dict(r) for r in db.execute(sql, params).fetchall()]
    total_calc = sum(p['calc_amount'] or 0 for p in payrolls)
    total_adjust = sum(p['adjust_amount'] or 0 for p in payrolls)
    total_final = sum(p['final_amount'] or 0 for p in payrolls)

    return render_template('payroll/list.html', payrolls=payrolls,
                           total_calc=total_calc, total_adjust=total_adjust, total_final=total_final)


@app.route('/payroll/confirm', methods=['POST'])
def payroll_confirm():
    """급여 확정: 미확정 직원에 대해 Payroll + Payroll_Detail 스냅샷 생성"""
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    year, month = parse_month(month_str)
    pay_month = f"{year}-{str(month).zfill(2)}"

    # 당월 출근한 직원 목록
    month_start = f"{pay_month}-01"
    month_end = f"{pay_month}-{calendar.monthrange(year, month)[1]}"
    staff_ids = [dict(r) for r in db.execute("""
        SELECT DISTINCT a.staff_id FROM Attendance a
        JOIN Staff st ON a.staff_id = st.staff_id
        WHERE a.date >= ? AND a.date <= ? AND a.status = '출근'
    """, (month_start, month_end)).fetchall()]

    created = 0
    for srow in staff_ids:
        staff_id = srow['staff_id']
        # 이미 확정되어 있으면 스킵
        existing = db.execute(
            "SELECT payroll_id FROM Payroll WHERE staff_id = ? AND pay_month = ? AND is_confirmed = 1",
            (staff_id, pay_month)
        ).fetchone()
        if existing:
            continue

        staff = dict(db.execute("SELECT * FROM Staff WHERE staff_id = ?", (staff_id,)).fetchone())

        # 거래처별 1/n 배분 출근일수로 지급액 계산
        clients_worked = [dict(r) for r in db.execute("""
            SELECT DISTINCT client_id FROM Attendance
            WHERE staff_id = ? AND date >= ? AND date <= ? AND status = '출근'
        """, (staff_id, month_start, month_end)).fetchall()]

        calc_amount = 0
        detail_data = []
        for crow in clients_worked:
            client_id = crow['client_id']
            effective = get_effective_contract(client_id, f"{pay_month}-01")
            if not effective:
                continue
            visit_count = get_visit_count_with_sharing(staff_id, client_id, year, month)
            scheduled_count = count_scheduled_days(client_id, year, month)
            unit_pay = effective['staff_pay_amount'] or 0

            if effective['contract_type'] == '단가형':
                # visit_count가 1/n 반영이므로 정수 방문 횟수로 계산
                base_pay = int(unit_pay * visit_count)
            elif scheduled_count > 0:
                base_pay = int(unit_pay / scheduled_count * visit_count)
            else:
                base_pay = 0

            # 외주: 부가세 10% 가산 (4.6)
            if staff['employment_type'] == '외주':
                base_pay = int(base_pay * 1.1)

            expense_amount = get_expense_sum_all(client_id, year, month) if False else 0  # 경비는 별도 처리
            subtotal = base_pay + expense_amount
            calc_amount += subtotal

            detail_data.append({
                'client_id': client_id,
                'client_name': effective['client_name'],
                'unit_pay_amount': unit_pay,
                'scheduled_count': scheduled_count,
                'visit_count': visit_count,
                'base_pay': base_pay,
                'expense_amount': expense_amount,
                'subtotal': subtotal,
            })

        # 프리랜서: 3.3% 원천징수 (4.6) - calc_amount는 세전 총액
        # final_amount에서 원천징수 분리되나, 여기서는 calc_amount = 세전, final = calc - withholding
        if staff['employment_type'] == '프리랜서':
            final_amount = calc_amount - int(calc_amount * 0.033)
        else:
            final_amount = calc_amount

        payroll_id = generate_id('Payroll', 'P')
        db.execute("""
            INSERT INTO Payroll (payroll_id, pay_month, staff_id, calc_amount, adjust_amount,
                final_amount, is_confirmed, memo)
            VALUES (?,?,?,?,0,?,1,'')
        """, (payroll_id, pay_month, staff_id, calc_amount, final_amount))

        # Payroll_Detail 스냅샷
        for d in detail_data:
            detail_id = generate_id('Payroll_Detail', 'PD')
            db.execute("""
                INSERT INTO Payroll_Detail (detail_id, payroll_id, client_id, client_name,
                    unit_pay_amount, scheduled_count, visit_count, base_pay, expense_amount, subtotal)
                VALUES (?,?,?,?,?,?,?,?,?,?)
            """, (detail_id, payroll_id, d['client_id'], d['client_name'],
                  d['unit_pay_amount'], d['scheduled_count'], d['visit_count'],
                  d['base_pay'], d['expense_amount'], d['subtotal']))

        # 프리랜서인 경우 Accounting_Freelancer 자동 생성
        if staff['employment_type'] == '프리랜서':
            existing_af = db.execute(
                "SELECT acc_id FROM Accounting_Freelancer WHERE staff_id = ? AND pay_month = ?",
                (staff_id, pay_month)
            ).fetchone()
            if not existing_af:
                gross = calc_amount
                withholding = int(gross * 0.033)
                net = gross - withholding
                visit_total = sum(d['visit_count'] for d in detail_data)
                acc_id = generate_id('Accounting_Freelancer', 'AF')
                db.execute("""
                    INSERT INTO Accounting_Freelancer (acc_id, pay_month, staff_id, staff_name,
                        visit_count, gross_amount, withholding_tax, net_amount, is_submitted, memo)
                    VALUES (?,?,?,?,?,?,?,?,0,'')
                """, (acc_id, pay_month, staff_id, staff['staff_name'],
                      int(visit_total), gross, withholding, net))

        created += 1

    db.commit()
    return jsonify({'success': True, 'message': f'{created}명의 급여가 확정되었습니다.'})


@app.route('/payroll/<payroll_id>')
def payroll_detail(payroll_id):
    db = get_db()
    payroll = dict(db.execute("SELECT * FROM Payroll WHERE payroll_id = ?", (payroll_id,)).fetchone())
    details = [dict(r) for r in db.execute(
        "SELECT * FROM Payroll_Detail WHERE payroll_id = ? ORDER BY client_id", (payroll_id,)
    ).fetchall()]
    return render_template('payroll/detail.html', payroll=payroll, details=details)


@app.route('/payroll/adjust/<payroll_id>')
def payroll_adjust_form(payroll_id):
    db = get_db()
    p = dict(db.execute("SELECT * FROM Payroll WHERE payroll_id = ?", (payroll_id,)).fetchone())
    return render_template('payroll/adjust_form.html', payroll=p)


@app.route('/payroll/adjust/<payroll_id>', methods=['POST'])
def payroll_adjust_submit(payroll_id):
    db = get_db()
    f = request.form
    adjust = int(f.get('adjust_amount') or 0)
    # 현재 calc_amount 조회 후 final 재계산
    p = dict(db.execute("SELECT calc_amount FROM Payroll WHERE payroll_id = ?", (payroll_id,)).fetchone())
    final_amount = (p['calc_amount'] or 0) + adjust
    db.execute("""
        UPDATE Payroll SET adjust_amount=?, final_amount=?, pay_date=?, memo=?
        WHERE payroll_id=?
    """, (adjust, final_amount, f.get('pay_date') or None, f.get('memo'), payroll_id))
    db.commit()
    return '<script>closeModal(); location.reload();</script>'


# ═══════════════════════════════════════════════════════════
# 경비 (Expenses)
# ═══════════════════════════════════════════════════════════
@app.route('/expenses')
def expenses():
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    sql = """
        SELECT e.*, c.client_name, st.staff_name
        FROM Expenses e
        LEFT JOIN Clients c ON e.client_id = c.client_id
        LEFT JOIN Staff st ON e.staff_id = st.staff_id
        WHERE e.submit_month = ?
    """
    params = [month_str]

    account_subject = request.args.get('account_subject')
    burden_type = request.args.get('burden_type')
    if account_subject:
        sql += " AND e.account_subject = ?"
        params.append(account_subject)
    if burden_type:
        sql += " AND e.burden_type = ?"
        params.append(burden_type)
    sql += " ORDER BY e.expense_date DESC"

    rows = [dict(r) for r in db.execute(sql, params).fetchall()]

    # 계정과목별 합계
    subject_totals = {}
    for r in db.execute("""
        SELECT account_subject, SUM(amount) as total
        FROM Expenses WHERE submit_month = ? GROUP BY account_subject
    """, (month_str,)).fetchall():
        subject_totals[r['account_subject']] = r['total']

    return render_template('expenses/list.html', expenses=rows,
                           subject_totals=subject_totals, current_month=month_str)


@app.route('/expenses/form')
@app.route('/expenses/form/<expense_id>')
def expense_form(expense_id=None):
    db = get_db()
    e = None
    if expense_id:
        e = dict(db.execute("SELECT * FROM Expenses WHERE expense_id = ?", (expense_id,)).fetchone())
    return render_template('expenses/form.html', expense=e,
                           client_list=get_all_clients(), staff_list=get_all_staff(),
                           today=get_today(), current_month=get_current_month())


@app.route('/expenses/form', methods=['POST'])
@app.route('/expenses/form/<expense_id>', methods=['POST'])
def expense_form_submit(expense_id=None):
    db = get_db()
    f = request.form

    # 영수증 이미지 처리
    receipt_blob = None
    file = request.files.get('receipt_image')
    if file and file.filename:
        receipt_blob = file.read()

    if expense_id:
        if receipt_blob:
            db.execute("""
                UPDATE Expenses SET expense_date=?, client_id=?, staff_id=?, description=?, amount=?,
                    burden_type=?, payment_method=?, account_subject=?, linked_account=?,
                    receipt_image=?, submit_month=?, memo=?
                WHERE expense_id=?
            """, (f['expense_date'], f.get('client_id') or None, f.get('staff_id') or None,
                  f['description'], f.get('amount') or 0, f.get('burden_type'),
                  f.get('payment_method'), f.get('account_subject'), f.get('linked_account'),
                  receipt_blob, f.get('submit_month') or get_current_month(),
                  f.get('memo'), expense_id))
        else:
            db.execute("""
                UPDATE Expenses SET expense_date=?, client_id=?, staff_id=?, description=?, amount=?,
                    burden_type=?, payment_method=?, account_subject=?, linked_account=?,
                    submit_month=?, memo=?
                WHERE expense_id=?
            """, (f['expense_date'], f.get('client_id') or None, f.get('staff_id') or None,
                  f['description'], f.get('amount') or 0, f.get('burden_type'),
                  f.get('payment_method'), f.get('account_subject'), f.get('linked_account'),
                  f.get('submit_month') or get_current_month(), f.get('memo'), expense_id))
    else:
        new_id = generate_id('Expenses', 'R')
        db.execute("""
            INSERT INTO Expenses (expense_id, attendance_id, expense_date, client_id, staff_id,
                description, amount, burden_type, payment_method, account_subject, linked_account,
                receipt_image, submit_month, is_submitted, memo)
            VALUES (?,NULL,?,?,?,?,?,?,?,?,?,?,?,0,?)
        """, (new_id, f['expense_date'], f.get('client_id') or None, f.get('staff_id') or None,
              f['description'], f.get('amount') or 0, f.get('burden_type'),
              f.get('payment_method'), f.get('account_subject'), f.get('linked_account'),
              receipt_blob, f.get('submit_month') or get_current_month(), f.get('memo')))
    db.commit()
    return '<script>closeModal(); location.reload();</script>'


@app.route('/expenses/delete', methods=['POST'])
def expenses_delete():
    db = get_db()
    ids = request.get_json().get('ids', [])
    for eid in ids:
        db.execute("DELETE FROM Expenses WHERE expense_id = ?", (eid,))
    db.commit()
    return jsonify({'success': True, 'count': len(ids)})


# ═══════════════════════════════════════════════════════════
# 휴일 (Holiday)
# ═══════════════════════════════════════════════════════════
@app.route('/holidays')
def holidays():
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    sql = "SELECT * FROM Holiday WHERE strftime('%Y-%m', date) = ? ORDER BY date"
    rows = [dict(r) for r in db.execute(sql, (month_str,)).fetchall()]
    return render_template('holidays/list.html', holidays=rows, current_month=month_str)


@app.route('/holidays/form')
@app.route('/holidays/form/<holiday_id>')
def holiday_form(holiday_id=None):
    db = get_db()
    h = None
    if holiday_id:
        h = dict(db.execute("SELECT * FROM Holiday WHERE holiday_id = ?", (holiday_id,)).fetchone())
    return render_template('holidays/form.html', holiday=h, client_list=get_all_clients())


@app.route('/holidays/form', methods=['POST'])
@app.route('/holidays/form/<holiday_id>', methods=['POST'])
def holiday_form_submit(holiday_id=None):
    db = get_db()
    f = request.form
    if holiday_id:
        db.execute("""
            UPDATE Holiday SET date=?, holiday_name=?, holiday_type=?, client_id=?, next_work_date=?
            WHERE holiday_id=?
        """, (f['date'], f.get('holiday_name'), f.get('holiday_type'),
              f.get('client_id') or None, f.get('next_work_date') or None, holiday_id))
    else:
        new_id = generate_id('Holiday', 'HO')
        db.execute("""
            INSERT INTO Holiday (holiday_id, date, holiday_name, holiday_type, client_id, next_work_date)
            VALUES (?,?,?,?,?,?)
        """, (new_id, f['date'], f.get('holiday_name'), f.get('holiday_type'),
              f.get('client_id') or None, f.get('next_work_date') or None))
    db.commit()
    return '<script>closeModal(); location.reload();</script>'


@app.route('/holidays/delete', methods=['POST'])
def holidays_delete():
    db = get_db()
    ids = request.get_json().get('ids', [])
    for hid in ids:
        db.execute("DELETE FROM Holiday WHERE holiday_id = ?", (hid,))
    db.commit()
    return jsonify({'success': True, 'count': len(ids)})


# ═══════════════════════════════════════════════════════════
# 프리랜서 지급 (Accounting_Freelancer)
# ═══════════════════════════════════════════════════════════
@app.route('/freelancer')
def freelancer():
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    rows = [dict(r) for r in db.execute("""
        SELECT af.*, st.resident_number
        FROM Accounting_Freelancer af
        LEFT JOIN Staff st ON af.staff_id = st.staff_id
        WHERE af.pay_month = ?
        ORDER BY af.staff_id
    """, (month_str,)).fetchall()]

    # 주민번호 마스킹
    for r in rows:
        rn = r.get('resident_number') or ''
        if len(rn) >= 8:
            r['resident_number_masked'] = rn[:8] + '******'
        elif rn:
            r['resident_number_masked'] = rn[:2] + '**-******'
        else:
            r['resident_number_masked'] = '-'

    total_gross = sum(r['gross_amount'] or 0 for r in rows)
    total_withholding = sum(r['withholding_tax'] or 0 for r in rows)
    total_net = sum(r['net_amount'] or 0 for r in rows)

    return render_template('accounting/freelancer.html', freelancers=rows,
                           total_gross=total_gross, total_withholding=total_withholding,
                           total_net=total_net)


@app.route('/freelancer/generate', methods=['POST'])
def freelancer_generate():
    """프리랜서 지급내역 수동 집계 (Payroll 확정 데이터에서)"""
    db = get_db()
    month_str = request.args.get('month', get_current_month())
    pay_month = month_str

    # 해당월 Payroll 확정 + 프리랜서 필터
    payrolls = [dict(r) for r in db.execute("""
        SELECT p.*, st.employment_type, st.staff_name
        FROM Payroll p
        JOIN Staff st ON p.staff_id = st.staff_id
        WHERE p.pay_month = ? AND p.is_confirmed = 1 AND st.employment_type = '프리랜서'
    """, (pay_month,)).fetchall()]

    created = 0
    for p in payrolls:
        existing = db.execute(
            "SELECT acc_id FROM Accounting_Freelancer WHERE staff_id = ? AND pay_month = ?",
            (p['staff_id'], pay_month)
        ).fetchone()
        if existing:
            continue

        gross = p['calc_amount']
        withholding = int(gross * 0.033)
        net = gross - withholding

        # 방문횟수 집계
        year, month = parse_month(pay_month)
        month_start = f"{pay_month}-01"
        month_end = f"{pay_month}-{calendar.monthrange(year, month)[1]}"
        visit_total = db.execute("""
            SELECT COUNT(DISTINCT date) as cnt FROM Attendance
            WHERE staff_id = ? AND date >= ? AND date <= ? AND status = '출근'
        """, (p['staff_id'], month_start, month_end)).fetchone()['cnt']

        acc_id = generate_id('Accounting_Freelancer', 'AF')
        db.execute("""
            INSERT INTO Accounting_Freelancer (acc_id, pay_month, staff_id, staff_name,
                visit_count, gross_amount, withholding_tax, net_amount, is_submitted, memo)
            VALUES (?,?,?,?,?,?,?,?,0,'')
        """, (acc_id, pay_month, p['staff_id'], p['staff_name'],
              visit_total, gross, withholding, net))
        created += 1

    db.commit()
    return jsonify({'success': True, 'message': f'{created}건의 프리랜서 지급내역이 생성되었습니다.'})


# ═══════════════════════════════════════════════════════════
# 제출 현황 (Submission)
# ═══════════════════════════════════════════════════════════
@app.route('/submission')
def submission():
    db = get_db()
    month_str = request.args.get('month', get_current_month())

    # 경비 제출 현황
    expense_total = db.execute(
        "SELECT COUNT(*) as cnt FROM Expenses WHERE submit_month = ?", (month_str,)
    ).fetchone()['cnt']
    expense_submitted = db.execute(
        "SELECT COUNT(*) as cnt FROM Expenses WHERE submit_month = ? AND is_submitted = 1", (month_str,)
    ).fetchone()['cnt']

    # 프리랜서 제출 현황
    freelancer_total = db.execute(
        "SELECT COUNT(*) as cnt FROM Accounting_Freelancer WHERE pay_month = ?", (month_str,)
    ).fetchone()['cnt']
    freelancer_submitted = db.execute(
        "SELECT COUNT(*) as cnt FROM Accounting_Freelancer WHERE pay_month = ? AND is_submitted = 1", (month_str,)
    ).fetchone()['cnt']

    # 세금계산서 발행 현황
    billing_total = db.execute(
        "SELECT COUNT(*) as cnt FROM Billing WHERE bill_month = ? AND is_confirmed = 1", (month_str,)
    ).fetchone()['cnt']
    tax_invoiced = db.execute(
        "SELECT COUNT(*) as cnt FROM Billing WHERE bill_month = ? AND is_confirmed = 1 AND is_tax_invoiced = 1", (month_str,)
    ).fetchone()['cnt']

    # 미제출 건
    unsubmitted_expenses = [dict(r) for r in db.execute(
        "SELECT * FROM Expenses WHERE submit_month = ? AND is_submitted = 0 ORDER BY expense_date", (month_str,)
    ).fetchall()]
    unsubmitted_freelancers = [dict(r) for r in db.execute(
        "SELECT * FROM Accounting_Freelancer WHERE pay_month = ? AND is_submitted = 0", (month_str,)
    ).fetchall()]

    return render_template('accounting/submission.html',
                           expense_total=expense_total, expense_submitted=expense_submitted,
                           freelancer_total=freelancer_total, freelancer_submitted=freelancer_submitted,
                           billing_total=billing_total, tax_invoiced=tax_invoiced,
                           unsubmitted_expenses=unsubmitted_expenses,
                           unsubmitted_freelancers=unsubmitted_freelancers)


# ═══════════════════════════════════════════════════════════
# 계약 변경 이력 (Contract History)
# ═══════════════════════════════════════════════════════════
@app.route('/contract-history/amount')
def contract_history_amount():
    db = get_db()
    client_id = request.args.get('client_id')
    sql = """
        SELECT h.*, c.client_name
        FROM Contract_History_Amount h
        LEFT JOIN Clients c ON h.client_id = c.client_id
    """
    params = []
    if client_id:
        sql += " WHERE h.client_id = ?"
        params.append(client_id)
    sql += " ORDER BY h.change_date DESC"
    rows = [dict(r) for r in db.execute(sql, params).fetchall()]
    return render_template('contract_history/amount.html', histories=rows, client_list=get_all_clients())


@app.route('/contract-history/amount/form', methods=['GET', 'POST'])
def contract_history_amount_form():
    db = get_db()
    if request.method == 'POST':
        f = request.form
        new_id = generate_id('Contract_History_Amount', 'CA')
        db.execute("""
            INSERT INTO Contract_History_Amount (history_id, client_id, change_date, contract_amount, staff_pay_amount, memo)
            VALUES (?,?,?,?,?,?)
        """, (new_id, f['client_id'], f['change_date'], f.get('contract_amount') or None,
              f.get('staff_pay_amount') or None, f.get('memo')))
        # Clients.amount_change_date 자동 업데이트
        db.execute("UPDATE Clients SET amount_change_date = ? WHERE client_id = ?",
                   (f['change_date'], f['client_id']))
        db.commit()
        return '<script>closeModal(); location.href="' + url_for('contract_history_amount') + '";</script>'
    return render_template('contract_history/form.html', history_type='amount', client_list=get_all_clients(), staff_list=[])


@app.route('/contract-history/schedule')
def contract_history_schedule():
    db = get_db()
    client_id = request.args.get('client_id')
    sql = """
        SELECT h.*, c.client_name
        FROM Contract_History_Schedule h
        LEFT JOIN Clients c ON h.client_id = c.client_id
    """
    params = []
    if client_id:
        sql += " WHERE h.client_id = ?"
        params.append(client_id)
    sql += " ORDER BY h.change_date DESC"
    rows = [dict(r) for r in db.execute(sql, params).fetchall()]
    return render_template('contract_history/schedule.html', histories=rows, client_list=get_all_clients())


@app.route('/contract-history/schedule/form', methods=['GET', 'POST'])
def contract_history_schedule_form():
    db = get_db()
    if request.method == 'POST':
        f = request.form
        new_id = generate_id('Contract_History_Schedule', 'CS')
        db.execute("""
            INSERT INTO Contract_History_Schedule (history_id, client_id, change_date, days_of_week, week_condition, memo)
            VALUES (?,?,?,?,?,?)
        """, (new_id, f['client_id'], f['change_date'], f.get('days_of_week'),
              f.get('week_condition'), f.get('memo')))
        # Clients.schedule_change_date 자동 업데이트
        db.execute("UPDATE Clients SET schedule_change_date = ? WHERE client_id = ?",
                   (f['change_date'], f['client_id']))
        db.commit()
        return '<script>closeModal(); location.href="' + url_for('contract_history_schedule') + '";</script>'
    return render_template('contract_history/form.html', history_type='schedule', client_list=get_all_clients(), staff_list=[])


@app.route('/contract-history/staff')
def contract_history_staff():
    db = get_db()
    client_id = request.args.get('client_id')
    sql = """
        SELECT h.*, c.client_name, st.staff_name
        FROM Contract_History_Staff h
        LEFT JOIN Clients c ON h.client_id = c.client_id
        LEFT JOIN Staff st ON h.staff_id = st.staff_id
    """
    params = []
    if client_id:
        sql += " WHERE h.client_id = ?"
        params.append(client_id)
    sql += " ORDER BY h.change_date DESC"
    rows = [dict(r) for r in db.execute(sql, params).fetchall()]
    return render_template('contract_history/staff.html', histories=rows, client_list=get_all_clients())


@app.route('/contract-history/staff/form', methods=['GET', 'POST'])
def contract_history_staff_form():
    db = get_db()
    if request.method == 'POST':
        f = request.form
        new_id = generate_id('Contract_History_Staff', 'CT')
        db.execute("""
            INSERT INTO Contract_History_Staff (history_id, client_id, change_date, staff_id, memo)
            VALUES (?,?,?,?,?)
        """, (new_id, f['client_id'], f['change_date'], f.get('staff_id') or None, f.get('memo')))
        # Clients.staff_change_date 자동 업데이트
        db.execute("UPDATE Clients SET staff_change_date = ? WHERE client_id = ?",
                   (f['change_date'], f['client_id']))
        db.commit()
        return '<script>closeModal(); location.href="' + url_for('contract_history_staff') + '";</script>'
    return render_template('contract_history/form.html', history_type='staff',
                           client_list=get_all_clients(), staff_list=get_all_staff())


# ═══════════════════════════════════════════════════════════
# 메인 실행
# ═══════════════════════════════════════════════════════════
if __name__ == '__main__':
    app.run(host='0.0.0.0', port=PORT, debug=True)
