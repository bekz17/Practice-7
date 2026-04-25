import csv
import re
import sys
from pathlib import Path

import psycopg2
from psycopg2 import errors as pg_errors

from connect import connect_db

# ASCII-only patterns: reject hidden Unicode / control characters in user-facing fields.
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z\s\-'.]{0,99}$")
_PHONE_RE = re.compile(r"^[0-9]{5,20}$")

_CONTACTS_FILENAME = "contacts.csv"


def _script_dir():
    return Path(__file__).resolve().parent


def _contacts_csv_path():
    return _script_dir() / _CONTACTS_FILENAME


def validate_first_name(value):
    value = (value or "").strip()
    if not value:
        return None, "First name cannot be empty."
    if not _NAME_RE.match(value):
        return None, (
            "Invalid first name. Use letters, spaces, hyphen, apostrophe, or period; "
            "ASCII only; max 100 characters."
        )
    return value, None


def validate_phone(value):
    value = (value or "").strip()
    if not value:
        return None, "Phone cannot be empty."
    if not _PHONE_RE.match(value):
        return None, "Invalid phone. Use 5-20 digits only (ASCII 0-9)."
    return value, None


def _escape_like_pattern(value):
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")




def ensure_table(conn):
    try:
        with conn.cursor() as cur:
            cur.execute(
                """
                CREATE TABLE IF NOT EXISTS contacts (
                    id SERIAL PRIMARY KEY,
                    first_name VARCHAR(100) NOT NULL,
                    phone VARCHAR(20) NOT NULL UNIQUE
                );
                """
            )
        conn.commit()
    except Exception as e:
        conn.rollback()
        print("Failed to create or verify table:", e)
        raise


def insert_from_csv():
    csv_path = _contacts_csv_path()
    if not csv_path.is_file():
        print("CSV file not found:", csv_path)
        return
    try:
        with open(csv_path, encoding="utf-8", newline="") as f:
            reader = csv.reader(f)
            rows = list(reader)
    except UnicodeDecodeError as e:
        print("Encoding error reading CSV (expected UTF-8):", e)
        return
    except OSError as e:
        print("Could not read CSV file:", e)
        return

    conn = None
    inserted = 0
    skipped = 0
    try:
        conn = connect_db()
        ensure_table(conn)
        # One transaction per row so one bad row cannot roll back prior inserts.
        conn.autocommit = True
        with conn.cursor() as cur:
            for row in rows:
                if not row or all((c or "").strip() == "" for c in row):
                    skipped += 1
                    continue
                if len(row) < 2:
                    skipped += 1
                    continue
                raw_name, raw_phone = row[0], row[1]
                name = (raw_name or "").strip()
                phone = (raw_phone or "").strip()
                ok_name, _err_name = validate_first_name(name)
                ok_phone, _err_phone = validate_phone(phone)
                if ok_name is None or ok_phone is None:
                    skipped += 1
                    continue
                try:
                    cur.execute(
                        """
                        INSERT INTO contacts (first_name, phone)
                        VALUES (%s, %s)
                        ON CONFLICT (phone) DO NOTHING;
                        """,
                        (ok_name, ok_phone),
                    )
                    if cur.rowcount:
                        inserted += 1
                    else:
                        skipped += 1
                except pg_errors.Error as e:
                    print("Row insert failed:", e)
                    skipped += 1
                    continue
        print("CSV import finished. Inserted:", inserted, "Skipped:", skipped)
    except Exception as e:
        print("CSV import aborted:", e)
    finally:
        if conn:
            conn.close()


def insert_from_console():
    name_in = input("First name: ")
    phone_in = input("Phone: ")
    ok_name, err_name = validate_first_name(name_in)
    ok_phone, err_phone = validate_phone(phone_in)
    if err_name:
        print(err_name)
        return
    if err_phone:
        print(err_phone)
        return
    conn = None
    try:
        conn = connect_db()
        ensure_table(conn)
        with conn.cursor() as cur:
            cur.execute(
                """
                INSERT INTO contacts (first_name, phone)
                VALUES (%s, %s)
                ON CONFLICT (phone) DO NOTHING;
                """,
                (ok_name, ok_phone),
            )
            if cur.rowcount == 0:
                print("No row inserted (duplicate phone or conflict).")
            else:
                print("Contact added.")
        conn.commit()
    except pg_errors.UniqueViolation as e:
        if conn:
            conn.rollback()
        print("Duplicate phone:", e)
    except Exception as e:
        if conn:
            conn.rollback()
        print("Insert failed:", e)
    finally:
        if conn:
            conn.close()


def update_contact():
    current = input("Current first name (exact match, case-insensitive): ").strip()
    ok_current, err = validate_first_name(current)
    if err:
        print(err)
        return
    new_name_in = input("New first name (leave empty to keep): ").strip()
    new_phone_in = input("New phone (leave empty to keep): ").strip()
    new_name = None
    new_phone = None
    if new_name_in:
        new_name, err_n = validate_first_name(new_name_in)
        if err_n:
            print(err_n)
            return
    if new_phone_in:
        new_phone, err_p = validate_phone(new_phone_in)
        if err_p:
            print(err_p)
            return
    if new_name is None and new_phone is None:
        print("Nothing to update: provide a new name or phone.")
        return

    conn = None
    try:
        conn = connect_db()
        with conn.cursor() as cur:
            cur.execute(
                "SELECT COUNT(*) FROM contacts WHERE LOWER(first_name) = LOWER(%s);",
                (ok_current,),
            )
            (cnt,) = cur.fetchone()
            if cnt == 0:
                print("No contact with that first name.")
                return
            if new_name is not None and new_phone is not None:
                cur.execute(
                    """
                    UPDATE contacts
                    SET first_name = %s, phone = %s
                    WHERE LOWER(first_name) = LOWER(%s);
                    """,
                    (new_name, new_phone, ok_current),
                )
            elif new_name is not None:
                cur.execute(
                    """
                    UPDATE contacts
                    SET first_name = %s
                    WHERE LOWER(first_name) = LOWER(%s);
                    """,
                    (new_name, ok_current),
                )
            else:
                cur.execute(
                    """
                    UPDATE contacts
                    SET phone = %s
                    WHERE LOWER(first_name) = LOWER(%s);
                    """,
                    (new_phone, ok_current),
                )
            updated = cur.rowcount
        conn.commit()
        print("Updated rows:", updated)
    except pg_errors.UniqueViolation as e:
        if conn:
            conn.rollback()
        print("Update failed: phone already exists.", e)
    except Exception as e:
        if conn:
            conn.rollback()
        print("Update failed:", e)
    finally:
        if conn:
            conn.close()


def _print_rows(rows):
    if not rows:
        print("No contacts found.")
        return
    for r in rows:
        print("id=%s  name=%s  phone=%s" % (r[0], r[1], r[2]))


def query_contacts():
    print("1) Show all")
    print("2) Search by name (contains, case-insensitive)")
    print("3) Search by phone prefix")
    choice = input("Choice: ").strip()
    conn = None
    try:
        conn = connect_db()
        ensure_table(conn)
        with conn.cursor() as cur:
            if choice == "1":
                cur.execute(
                    "SELECT id, first_name, phone FROM contacts ORDER BY id;"
                )
                _print_rows(cur.fetchall())
            elif choice == "2":
                q = input("Name contains: ").strip()
                if not q:
                    print("Empty search.")
                    return
                # Search pattern: only allow ASCII letters/digits/spaces for query safety.
                safe = re.sub(r"[^A-Za-z0-9\s\-'.]", "", q)
                if not safe.strip():
                    print("Invalid search characters removed; nothing left to search.")
                    return
                like_body = _escape_like_pattern(safe)
                cur.execute(
                    """
                    SELECT id, first_name, phone FROM contacts
                    WHERE LOWER(first_name) LIKE LOWER(%s) ESCAPE '\\'
                    ORDER BY id;
                    """,
                    ("%{}%".format(like_body),),
                )
                _print_rows(cur.fetchall())
            elif choice == "3":
                prefix = input("Phone prefix (digits only): ").strip()
                prefix_digits = re.sub(r"\D", "", prefix)
                if not prefix_digits:
                    print("Prefix must contain at least one digit.")
                    return
                if not re.match(r"^[0-9]{1,20}$", prefix_digits):
                    print("Invalid phone prefix.")
                    return
                cur.execute(
                    """
                    SELECT id, first_name, phone FROM contacts
                    WHERE phone LIKE %s
                    ORDER BY id;
                    """,
                    (prefix_digits + "%",),
                )
                _print_rows(cur.fetchall())
            else:
                print("Invalid choice.")
    except Exception as e:
        print("Query failed:", e)
    finally:
        if conn:
            conn.close()


def delete_contact():
    print("Delete by: 1) first name  2) phone")
    mode = input("Choice: ").strip()
    conn = None
    try:
        conn = connect_db()
        ensure_table(conn)
        with conn.cursor() as cur:
            if mode == "1":
                name_in = input("First name: ").strip()
                ok_name, err = validate_first_name(name_in)
                if err:
                    print(err)
                    return
                cur.execute(
                    "DELETE FROM contacts WHERE LOWER(first_name) = LOWER(%s);",
                    (ok_name,),
                )
                deleted = cur.rowcount
            elif mode == "2":
                phone_in = input("Phone: ").strip()
                ok_phone, err = validate_phone(phone_in)
                if err:
                    print(err)
                    return
                cur.execute("DELETE FROM contacts WHERE phone = %s;", (ok_phone,))
                deleted = cur.rowcount
            else:
                print("Invalid choice.")
                return
        conn.commit()
        print("Deleted rows:", deleted)
    except Exception as e:
        if conn:
            conn.rollback()
        print("Delete failed:", e)
    finally:
        if conn:
            conn.close()


def main_menu():
    while True:
        print()
        print("PhoneBook (PostgreSQL)")
        print("1. Insert from CSV")
        print("2. Insert from console")
        print("3. Update contact")
        print("4. Query contacts")
        print("5. Delete contact")
        print("6. Exit")
        choice = input("Select option (1-6): ").strip()
        if choice == "1":
            insert_from_csv()
        elif choice == "2":
            insert_from_console()
        elif choice == "3":
            update_contact()
        elif choice == "4":
            query_contacts()
        elif choice == "5":
            delete_contact()
        elif choice == "6":
            print("Goodbye.")
            break
        else:
            print("Invalid option. Enter a number from 1 to 6.")


def main():
    try:
        main_menu()
    except KeyboardInterrupt:
        print("\nInterrupted. Exiting.")
        sys.exit(0)
    except EOFError:
        print("\nEOF. Exiting.")
        sys.exit(0)


if __name__ == "__main__":
    main()
