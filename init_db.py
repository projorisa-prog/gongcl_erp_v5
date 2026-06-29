"""공간클리닉 ERP DB 초기화 스크립트 - 14개 테이블 생성"""
import sqlite3
import os
from config import DB_PATH, DATA_DIR


def init_database():
    os.makedirs(DATA_DIR, exist_ok=True)

    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    cursor = conn.cursor()

    # ─────────────────────────────────────
    # 2.1 Clients (거래처 마스터)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Clients (
        client_id TEXT PRIMARY KEY,
        client_type TEXT NOT NULL,
        client_name TEXT NOT NULL UNIQUE,
        days_of_week TEXT,
        week_condition TEXT,
        holiday_condition TEXT,
        contract_type TEXT,
        default_staff_id TEXT,
        contract_amount INTEGER,
        staff_pay_amount INTEGER,
        burden_type TEXT,
        contract_start_date TEXT,
        termination_date TEXT,
        address TEXT,
        bill_date TEXT,
        amount_change_date TEXT,
        schedule_change_date TEXT,
        staff_change_date TEXT,
        FOREIGN KEY (default_staff_id) REFERENCES Staff(staff_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.2 Staff (직원 마스터)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Staff (
        staff_id TEXT PRIMARY KEY,
        staff_name TEXT NOT NULL,
        employment_type TEXT,
        resident_number TEXT,
        bank_name TEXT,
        account_number TEXT,
        hiring_date TEXT,
        separation_date TEXT,
        target_monthly_pay INTEGER DEFAULT 0
    );
    """)

    # ─────────────────────────────────────
    # 2.3 Schedules (일정)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Schedules (
        schedule_id TEXT PRIMARY KEY,
        client_id TEXT NOT NULL,
        date TEXT NOT NULL,
        assigned_staff_id TEXT,
        memo TEXT,
        FOREIGN KEY (client_id) REFERENCES Clients(client_id),
        FOREIGN KEY (assigned_staff_id) REFERENCES Staff(staff_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.4 Attendance (출근 데이터)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Attendance (
        attendance_id TEXT PRIMARY KEY,
        schedule_id TEXT,
        date TEXT NOT NULL,
        client_id TEXT NOT NULL,
        staff_id TEXT NOT NULL,
        status TEXT DEFAULT '출근',
        FOREIGN KEY (schedule_id) REFERENCES Schedules(schedule_id),
        FOREIGN KEY (client_id) REFERENCES Clients(client_id),
        FOREIGN KEY (staff_id) REFERENCES Staff(staff_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.5 Expenses (경비 통합)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Expenses (
        expense_id TEXT PRIMARY KEY,
        attendance_id TEXT,
        expense_date TEXT NOT NULL,
        client_id TEXT,
        staff_id TEXT,
        description TEXT,
        amount INTEGER DEFAULT 0,
        burden_type TEXT,
        payment_method TEXT,
        account_subject TEXT,
        linked_account TEXT,
        receipt_image BLOB,
        submit_month TEXT,
        is_submitted INTEGER DEFAULT 0,
        memo TEXT,
        FOREIGN KEY (attendance_id) REFERENCES Attendance(attendance_id),
        FOREIGN KEY (client_id) REFERENCES Clients(client_id),
        FOREIGN KEY (staff_id) REFERENCES Staff(staff_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.6 Contract_History_Amount (금액 변경 이력)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Contract_History_Amount (
        history_id TEXT PRIMARY KEY,
        client_id TEXT NOT NULL,
        change_date TEXT NOT NULL,
        contract_amount INTEGER,
        staff_pay_amount INTEGER,
        memo TEXT,
        FOREIGN KEY (client_id) REFERENCES Clients(client_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.7 Contract_History_Schedule (요일·주기 변경 이력)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Contract_History_Schedule (
        history_id TEXT PRIMARY KEY,
        client_id TEXT NOT NULL,
        change_date TEXT NOT NULL,
        days_of_week TEXT,
        week_condition TEXT,
        memo TEXT,
        FOREIGN KEY (client_id) REFERENCES Clients(client_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.8 Contract_History_Staff (담당직원 변경 이력)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Contract_History_Staff (
        history_id TEXT PRIMARY KEY,
        client_id TEXT NOT NULL,
        change_date TEXT NOT NULL,
        staff_id TEXT,
        memo TEXT,
        FOREIGN KEY (client_id) REFERENCES Clients(client_id),
        FOREIGN KEY (staff_id) REFERENCES Staff(staff_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.9 Holiday (휴일)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Holiday (
        holiday_id TEXT PRIMARY KEY,
        date TEXT NOT NULL,
        holiday_name TEXT,
        holiday_type TEXT,
        client_id TEXT,
        next_work_date TEXT,
        FOREIGN KEY (client_id) REFERENCES Clients(client_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.10 Payroll (급여 헤더)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Payroll (
        payroll_id TEXT PRIMARY KEY,
        pay_month TEXT NOT NULL,
        staff_id TEXT NOT NULL,
        calc_amount INTEGER DEFAULT 0,
        adjust_amount INTEGER DEFAULT 0,
        final_amount INTEGER DEFAULT 0,
        pay_date TEXT,
        is_confirmed INTEGER DEFAULT 0,
        memo TEXT,
        FOREIGN KEY (staff_id) REFERENCES Staff(staff_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.11 Payroll_Detail (급여 상세)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Payroll_Detail (
        detail_id TEXT PRIMARY KEY,
        payroll_id TEXT NOT NULL,
        client_id TEXT NOT NULL,
        client_name TEXT,
        unit_pay_amount INTEGER DEFAULT 0,
        scheduled_count INTEGER DEFAULT 0,
        visit_count REAL DEFAULT 0,
        base_pay INTEGER DEFAULT 0,
        expense_amount INTEGER DEFAULT 0,
        subtotal INTEGER DEFAULT 0,
        FOREIGN KEY (payroll_id) REFERENCES Payroll(payroll_id),
        FOREIGN KEY (client_id) REFERENCES Clients(client_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.12 Billing (청구 헤더)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Billing (
        billing_id TEXT PRIMARY KEY,
        bill_month TEXT NOT NULL,
        client_id TEXT NOT NULL,
        client_name TEXT,
        base_amount INTEGER DEFAULT 0,
        expense_amount INTEGER DEFAULT 0,
        vat_amount INTEGER DEFAULT 0,
        total_amount INTEGER DEFAULT 0,
        is_confirmed INTEGER DEFAULT 0,
        is_tax_invoiced INTEGER DEFAULT 0,
        memo TEXT,
        FOREIGN KEY (client_id) REFERENCES Clients(client_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.13 Billing_Detail (청구 상세)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Billing_Detail (
        detail_id TEXT PRIMARY KEY,
        billing_id TEXT NOT NULL,
        date TEXT,
        status TEXT,
        contract_amount INTEGER DEFAULT 0,
        scheduled_count INTEGER DEFAULT 0,
        visit_count INTEGER DEFAULT 0,
        base_amount INTEGER DEFAULT 0,
        expense_amount INTEGER DEFAULT 0,
        subtotal INTEGER DEFAULT 0,
        FOREIGN KEY (billing_id) REFERENCES Billing(billing_id)
    );
    """)

    # ─────────────────────────────────────
    # 2.14 Accounting_Freelancer (프리랜서 지급내역)
    # ─────────────────────────────────────
    cursor.execute("""
    CREATE TABLE IF NOT EXISTS Accounting_Freelancer (
        acc_id TEXT PRIMARY KEY,
        pay_month TEXT NOT NULL,
        staff_id TEXT NOT NULL,
        staff_name TEXT,
        visit_count INTEGER DEFAULT 0,
        gross_amount INTEGER DEFAULT 0,
        withholding_tax INTEGER DEFAULT 0,
        net_amount INTEGER DEFAULT 0,
        pay_date TEXT,
        is_submitted INTEGER DEFAULT 0,
        memo TEXT,
        FOREIGN KEY (staff_id) REFERENCES Staff(staff_id)
    );
    """)

    conn.commit()
    conn.close()
    print(f"DB 초기화 완료: {DB_PATH}")


if __name__ == '__main__':
    init_database()
