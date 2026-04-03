"""
QSU Attendance System - Complete Flask Backend
Fingerprint-based attendance system with 4 user types
Author: Ming2x & Jun2x
Date: January 2026
"""

from flask import Flask, render_template, jsonify, request, session, redirect, url_for, Response
from functools import wraps
import sqlite3
import hashlib
import secrets
from datetime import datetime, timedelta, time
import os
import base64
from io import BytesIO
from PIL import Image
import csv
import io
import time

# Fingerprint scanner integration (optional - comment out if not using)
try:
    from pyzkfp import ZKFP2
    FINGERPRINT_ENABLED = True
except ImportError:
    FINGERPRINT_ENABLED = False
    print("WARNING: pyzkfp not installed. Fingerprint features disabled.")

app = Flask(__name__,
            static_folder='static',
            template_folder='templates')
app.secret_key = secrets.token_hex(32)

# Configuration
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATABASE = os.path.join(SCRIPT_DIR, 'qsu_attendance.db')
UPLOAD_FOLDER = os.path.join(SCRIPT_DIR, 'uploads')
os.makedirs(UPLOAD_FOLDER, exist_ok=True)

# Global fingerprint scanner variable
zkfp2 = None
device_connected = False
students_cache = {}
registration_templates = []
registration_student_id = None

# ============================================================================
# DATABASE INITIALIZATION & UTILITIES
# ============================================================================

def get_db():
    """Get database connection"""
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    return conn

def init_db():
    """Initialize database with all required tables"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Users table (for all user types)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS users (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            user_type TEXT NOT NULL CHECK(user_type IN ('super_admin', 'secretary', 'faculty', 'student')),
            first_name TEXT NOT NULL,
            middle_name TEXT,
            last_name TEXT NOT NULL,
            phone TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            is_active INTEGER DEFAULT 1
        )
    ''')
    
    # Secretary table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS secretary (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL UNIQUE,
            employee_id TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    ''')
    
    # Courses table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS courses (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_code TEXT UNIQUE NOT NULL,
            course_name TEXT NOT NULL,
            description TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Sections table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS sections (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            course_id INTEGER NOT NULL,
            section_name TEXT NOT NULL,
            year_level INTEGER NOT NULL CHECK(year_level >= 1 AND year_level <= 4),
            adviser_id INTEGER,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (course_id) REFERENCES courses(id) ON DELETE CASCADE,
            FOREIGN KEY (adviser_id) REFERENCES users(id) ON DELETE SET NULL,
            UNIQUE(course_id, section_name, year_level)
        )
    ''')
    
    # Students table (extends users)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS students (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER UNIQUE NOT NULL,
            student_number TEXT UNIQUE NOT NULL,
            course_id INTEGER NOT NULL,
            year_level INTEGER NOT NULL CHECK(year_level >= 1 AND year_level <= 4),
            section_id INTEGER,
            enrollment_status TEXT DEFAULT 'pending' CHECK(enrollment_status IN ('pending', 'approved', 'enrolled', 'inactive')),
            fingerprint_enrolled INTEGER DEFAULT 0,
            fingerprint_template BLOB,
            fingerprint_id INTEGER UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE,
            FOREIGN KEY (course_id) REFERENCES courses(id),
            FOREIGN KEY (section_id) REFERENCES sections(id)
        )
    ''')
    
    # Subjects table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_code TEXT UNIQUE NOT NULL,
            subject_name TEXT NOT NULL,
            units INTEGER NOT NULL CHECK(units >= 1 AND units <= 6),
            description TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    # Faculty table (extends users)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS faculty (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER UNIQUE NOT NULL,
            employee_id TEXT UNIQUE,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE
        )
    ''')
    
    # Faculty assigned subjects
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS faculty_subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            faculty_id INTEGER NOT NULL,
            subject_id INTEGER NOT NULL,
            assigned_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (faculty_id) REFERENCES faculty(id) ON DELETE CASCADE,
            FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
            UNIQUE(faculty_id, subject_id)
        )
    ''')
    
    # Schedules table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS schedules (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            subject_id INTEGER NOT NULL,
            faculty_id INTEGER NOT NULL,
            section_id INTEGER NOT NULL,
            room_code TEXT NOT NULL,
            day_of_week TEXT NOT NULL CHECK(day_of_week IN ('Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday')),
            start_time TIME NOT NULL,
            end_time TIME NOT NULL,
            semester TEXT NOT NULL CHECK(semester IN ('1st', '2nd', 'Summer')),
            school_year TEXT NOT NULL,
            year_level INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (subject_id) REFERENCES subjects(id) ON DELETE CASCADE,
            FOREIGN KEY (faculty_id) REFERENCES faculty(id) ON DELETE CASCADE,
            FOREIGN KEY (section_id) REFERENCES sections(id) ON DELETE CASCADE
        )
    ''')
    
    # Student enrolled subjects
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS student_subjects (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            schedule_id INTEGER NOT NULL,
            enrollment_status TEXT DEFAULT 'pending' CHECK(enrollment_status IN ('pending', 'approved', 'rejected')),
            enrolled_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            approved_by INTEGER,
            approved_at TIMESTAMP,
            FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
            FOREIGN KEY (schedule_id) REFERENCES schedules(id) ON DELETE CASCADE,
            FOREIGN KEY (approved_by) REFERENCES users(id),
            UNIQUE(student_id, schedule_id)
        )
    ''')
    
    # Attendance records
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS attendance (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            student_id INTEGER NOT NULL,
            schedule_id INTEGER NOT NULL,
            date DATE NOT NULL,
            time_in TIME,
            time_out TIME,
            status TEXT NOT NULL CHECK(status IN ('present', 'late', 'absent')),
            remarks TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (student_id) REFERENCES students(id) ON DELETE CASCADE,
            FOREIGN KEY (schedule_id) REFERENCES schedules(id) ON DELETE CASCADE,
            UNIQUE(student_id, schedule_id, date)
        )
    ''')
    
    # Announcements table
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS announcements (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            title TEXT NOT NULL,
            content TEXT NOT NULL,
            status TEXT DEFAULT 'draft' CHECK(status IN ('draft', 'published')),
            created_by INTEGER NOT NULL,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            published_at TIMESTAMP,
            FOREIGN KEY (created_by) REFERENCES users(id)
        )
    ''')
    
    # Activity logs
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS activity_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            action TEXT NOT NULL,
            details TEXT,
            ip_address TEXT,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (user_id) REFERENCES users(id)
        )
    ''')
    
    conn.commit()
    
    # Create default super admin if not exists
    cursor.execute("SELECT COUNT(*) as count FROM users WHERE user_type = 'super_admin'")
    if cursor.fetchone()['count'] == 0:
        password_hash = hash_password('admin123')
        cursor.execute('''
            INSERT INTO users (email, password_hash, user_type, first_name, last_name)
            VALUES (?, ?, ?, ?, ?)
        ''', ('admin@qsu.edu.ph', password_hash, 'super_admin', 'System', 'Administrator'))
        conn.commit()
        print("Default super admin created (email: admin@qsu.edu.ph, password: admin123)")
    
    conn.close()
    print("Database initialized successfully")

def image_to_base64(img_data):
    """Convert image data to base64 string for display in browser"""
    try:
        img = Image.frombytes('L', (256, 288), img_data)
        buffered = BytesIO()
        img.save(buffered, format="PNG")
        img_str = base64.b64encode(buffered.getvalue()).decode()
        return f"data:image/png;base64,{img_str}"
    except Exception as e:
        print(f"Error converting image: {e}")
        return None

def load_fingerprints_from_db():
    """Load all fingerprints from database"""
    global students_cache

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id, fingerprint_template FROM students WHERE fingerprint_enrolled = 1 AND fingerprint_template IS NOT NULL')
    rows = cursor.fetchall()
    conn.close()

    students_cache = {}
    for row in rows:
        hex_data = row['fingerprint_template']
        if isinstance(hex_data, bytes):
            hex_data = hex_data.decode('utf-8')
        template = bytes.fromhex(hex_data)
        students_cache[row['id']] = {
            'template': template
        }
    print(f"Loaded {len(students_cache)} fingerprints from database")

def load_templates_to_device():
    """Load all templates from cache to device database"""
    global zkfp2, students_cache

    if not zkfp2:
        print("Cannot load templates: zkfp2 is None")
        return False

    if not students_cache:
        print("No templates to load to device")
        return True

    try:
        zkfp2.DBClear()
        loaded_count = 0
        for student_id, data in students_cache.items():
            try:
                zkfp2.DBAdd(student_id, data['template'])
                loaded_count += 1
            except Exception as e:
                print(f"Failed to load template for student {student_id}: {e}")
        print(f"Successfully loaded {loaded_count}/{len(students_cache)} templates to device")
        return True
    except Exception as e:
        print(f"Error loading templates to device: {e}")
        import traceback
        traceback.print_exc()
        return False

# ============================================================================
# AUTHENTICATION & AUTHORIZATION
# ============================================================================

def hash_password(password):
    """Hash password using SHA-256"""
    return hashlib.sha256(password.encode()).hexdigest()

def verify_password(password, password_hash):
    """Verify password against hash"""
    return hash_password(password) == password_hash

def login_required(f):
    """Decorator to require login"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if 'user_id' not in session:
            if request.path.startswith('/api/'):
                return jsonify({'success': False, 'message': 'Authentication required'}), 401
            else:
                return redirect('/signin')
        return f(*args, **kwargs)
    return decorated_function

def role_required(*roles):
    """Decorator to require specific user roles"""
    def decorator(f):
        @wraps(f)
        def decorated_function(*args, **kwargs):
            if 'user_id' not in session:
                if request.path.startswith('/api/'):
                    return jsonify({'success': False, 'message': 'Authentication required'}), 401
                else:
                    return redirect('/signin')
            if session.get('user_type') not in roles:
                if request.path.startswith('/api/'):
                    return jsonify({'success': False, 'message': 'Unauthorized access'}), 403
                else:
                    return redirect('/signin')
            return f(*args, **kwargs)
        return decorated_function
    return decorator

def log_activity(user_id, action, details=None):
    """Log user activity"""
    conn = get_db()
    cursor = conn.cursor()
    ip_address = request.remote_addr
    cursor.execute('''
        INSERT INTO activity_logs (user_id, action, details, ip_address)
        VALUES (?, ?, ?, ?)
    ''', (user_id, action, details, ip_address))
    conn.commit()
    conn.close()

# ============================================================================
# AUTHENTICATION ROUTES
# ============================================================================

@app.route('/api/auth/login', methods=['POST'])
def login():
    """User login"""
    data = request.json
    email = data.get('email')
    password = data.get('password')
    
    if not email or not password:
        return jsonify({'success': False, 'message': 'Email and password required'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM users WHERE email = ? AND is_active = 1', (email,))
    user = cursor.fetchone()

    if not user or not verify_password(password, user['password_hash']):
        conn.close()
        return jsonify({'success': False, 'message': 'Invalid credentials'}), 401

    # Check student enrollment status
    if user['user_type'] == 'student':
        cursor.execute('SELECT enrollment_status FROM students WHERE user_id = ?', (user['id'],))
        student = cursor.fetchone()
        if student and student['enrollment_status'] == 'pending':
            conn.close()
            return jsonify({'success': False, 'message': 'pending_account', 'details': 'Your account status is pending. We will email you once the account is approved.'}), 403

    conn.close()

    # Set session
    session['user_id'] = user['id']
    session['email'] = user['email']
    session['user_type'] = user['user_type']
    session['full_name'] = f"{user['first_name']} {user['last_name']}"

    # Log activity
    log_activity(user['id'], 'login', f"Logged in as {user['user_type']}")

    return jsonify({
        'success': True,
        'message': 'Login successful',
        'user': {
            'id': user['id'],
            'email': user['email'],
            'user_type': user['user_type'],
            'full_name': session['full_name']
        }
    })

@app.route('/api/auth/logout', methods=['POST'])
@login_required
def logout():
    """User logout"""
    log_activity(session['user_id'], 'logout', 'Logged out')
    session.clear()
    return jsonify({'success': True, 'message': 'Logged out successfully'})

@app.route('/api/auth/session', methods=['GET'])
def get_session():
    """Get current session info"""
    if 'user_id' in session:
        return jsonify({
            'success': True,
            'authenticated': True,
            'user': {
                'id': session['user_id'],
                'email': session['email'],
                'user_type': session['user_type'],
                'full_name': session['full_name']
            }
        })
    return jsonify({'success': True, 'authenticated': False})

@app.route('/api/auth/change-password', methods=['POST'])
@login_required
def change_password():
    """Change user password"""
    data = request.json
    current_password = data.get('current_password')
    new_password = data.get('new_password')
    confirm_password = data.get('confirm_password')
    
    if not all([current_password, new_password, confirm_password]):
        return jsonify({'success': False, 'message': 'All fields required'}), 400
    
    if new_password != confirm_password:
        return jsonify({'success': False, 'message': 'Passwords do not match'}), 400
    
    if len(new_password) < 6:
        return jsonify({'success': False, 'message': 'Password must be at least 6 characters'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT password_hash FROM users WHERE id = ?', (session['user_id'],))
    user = cursor.fetchone()
    
    if not verify_password(current_password, user['password_hash']):
        conn.close()
        return jsonify({'success': False, 'message': 'Current password incorrect'}), 400
    
    new_hash = hash_password(new_password)
    cursor.execute('UPDATE users SET password_hash = ? WHERE id = ?', (new_hash, session['user_id']))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'password_changed', 'Changed password')
    
    return jsonify({'success': True, 'message': 'Password changed successfully'})

# ============================================================================
# COURSE MANAGEMENT ROUTES (Super Admin)
# ============================================================================

@app.route('/api/courses', methods=['GET'])
def get_courses():
    """Get all courses"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT c.*, 
               COUNT(DISTINCT s.id) as section_count,
               COUNT(DISTINCT st.id) as student_count
        FROM courses c
        LEFT JOIN sections s ON c.id = s.course_id
        LEFT JOIN students st ON c.id = st.course_id
        GROUP BY c.id
        ORDER BY c.course_name
    ''')
    courses = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'courses': courses})

@app.route('/api/courses', methods=['POST'])
@login_required
@role_required('super_admin')
def create_course():
    """Create new course"""
    data = request.json
    course_code = data.get('course_code')
    course_name = data.get('course_name')
    description = data.get('description', '')
    
    if not course_code or not course_name:
        return jsonify({'success': False, 'message': 'Course code and name required'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    try:
        cursor.execute('''
            INSERT INTO courses (course_code, course_name, description)
            VALUES (?, ?, ?)
        ''', (course_code, course_name, description))
        conn.commit()
        course_id = cursor.lastrowid
        conn.close()
        
        log_activity(session['user_id'], 'course_created', f"Created course: {course_name}")
        
        return jsonify({
            'success': True,
            'message': 'Course created successfully',
            'course_id': course_id
        })
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({'success': False, 'message': 'Course code already exists'}), 400

@app.route('/api/courses/<int:course_id>', methods=['PUT'])
@login_required
@role_required('super_admin')
def update_course(course_id):
    """Update course"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE courses 
        SET course_code = ?, course_name = ?, description = ?
        WHERE id = ?
    ''', (data.get('course_code'), data.get('course_name'), data.get('description'), course_id))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'course_updated', f"Updated course ID: {course_id}")
    
    return jsonify({'success': True, 'message': 'Course updated successfully'})

@app.route('/api/courses/<int:course_id>', methods=['DELETE'])
@login_required
@role_required('super_admin')
def delete_course(course_id):
    """Delete course"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM courses WHERE id = ?', (course_id,))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'course_deleted', f"Deleted course ID: {course_id}")
    
    return jsonify({'success': True, 'message': 'Course deleted successfully'})

# ============================================================================
# SECTION MANAGEMENT ROUTES
# ============================================================================

@app.route('/api/sections', methods=['GET'])
@login_required
def get_sections():
    """Get all sections"""
    course_id = request.args.get('course_id')
    year_level = request.args.get('year_level')

    conn = get_db()
    cursor = conn.cursor()

    query = '''
        SELECT s.*,
               c.course_name, c.course_code,
               u.first_name || ' ' || u.last_name as adviser_name,
               COUNT(DISTINCT st.id) as student_count
        FROM sections s
        JOIN courses c ON s.course_id = c.id
        LEFT JOIN users u ON s.adviser_id = u.id
        LEFT JOIN students st ON s.id = st.section_id
    '''

    conditions = []
    params = []

    if course_id:
        conditions.append('s.course_id = ?')
        params.append(course_id)

    if year_level:
        conditions.append('s.year_level = ?')
        params.append(year_level)

    if conditions:
        query += ' WHERE ' + ' AND '.join(conditions)

    cursor.execute(query + ' GROUP BY s.id ORDER BY c.course_name, s.year_level, s.section_name', params)

    sections = [dict(row) for row in cursor.fetchall()]
    conn.close()

    return jsonify({'success': True, 'sections': sections})

@app.route('/api/sections', methods=['POST'])
@login_required
@role_required('super_admin')
def create_section():
    """Create new section"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    
    try:
        cursor.execute('''
            INSERT INTO sections (course_id, section_name, year_level, adviser_id)
            VALUES (?, ?, ?, ?)
        ''', (data.get('course_id'), data.get('section_name'), data.get('year_level'), data.get('adviser_id')))
        conn.commit()
        section_id = cursor.lastrowid
        conn.close()
        
        log_activity(session['user_id'], 'section_created', f"Created section: {data.get('section_name')}")
        
        return jsonify({
            'success': True,
            'message': 'Section created successfully',
            'section_id': section_id
        })
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({'success': False, 'message': 'Section already exists for this course and year level'}), 400

@app.route('/api/sections/<int:section_id>', methods=['PUT'])
@login_required
@role_required('super_admin')
def update_section(section_id):
    """Update section"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE sections 
        SET section_name = ?, year_level = ?, adviser_id = ?
        WHERE id = ?
    ''', (data.get('section_name'), data.get('year_level'), data.get('adviser_id'), section_id))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'section_updated', f"Updated section ID: {section_id}")
    
    return jsonify({'success': True, 'message': 'Section updated successfully'})

@app.route('/api/sections/<int:section_id>', methods=['DELETE'])
@login_required
@role_required('super_admin')
def delete_section(section_id):
    """Delete section"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM sections WHERE id = ?', (section_id,))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'section_deleted', f"Deleted section ID: {section_id}")
    
    return jsonify({'success': True, 'message': 'Section deleted successfully'})

# ============================================================================
# STUDENT MANAGEMENT ROUTES
# ============================================================================

@app.route('/api/students', methods=['GET'])
@login_required
def get_students():
    """Get all students with pagination and search"""
    status = request.args.get('status')  # pending, approved, enrolled, inactive
    course_id = request.args.get('course_id')
    section_id = request.args.get('section_id')
    fingerprint_enrolled = request.args.get('fingerprint_enrolled')
    search = request.args.get('search', '').strip()
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 10))

    conn = get_db()
    cursor = conn.cursor()

    offset = (page - 1) * per_page

    # Build WHERE clause
    where_clause = "WHERE 1=1"
    params = []

    if status:
        where_clause += ' AND s.enrollment_status = ?'
        params.append(status)

    if course_id:
        where_clause += ' AND s.course_id = ?'
        params.append(course_id)

    if section_id:
        where_clause += ' AND s.section_id = ?'
        params.append(section_id)

    if fingerprint_enrolled is not None:
        where_clause += ' AND s.fingerprint_enrolled = ?'
        params.append(int(fingerprint_enrolled))

    if search:
        where_clause += ' AND (u.first_name LIKE ? OR u.last_name LIKE ? OR s.student_number LIKE ?)'
        search_param = f'%{search}%'
        params.extend([search_param, search_param, search_param])

    # Get total count
    count_query = f'''
        SELECT COUNT(*) as total
        FROM students s
        JOIN users u ON s.user_id = u.id
        JOIN courses c ON s.course_id = c.id
        LEFT JOIN sections sec ON s.section_id = sec.id
        {where_clause}
    '''
    cursor.execute(count_query, params)
    total_count = cursor.fetchone()['total']

    # Get students with pagination
    query = f'''
        SELECT s.*,
               u.email, u.first_name, u.middle_name, u.last_name, u.phone,
               c.course_name, c.course_code,
               sec.section_name,
               u.is_active
        FROM students s
        JOIN users u ON s.user_id = u.id
        JOIN courses c ON s.course_id = c.id
        LEFT JOIN sections sec ON s.section_id = sec.id
        {where_clause}
        ORDER BY u.last_name, u.first_name
        LIMIT ? OFFSET ?
    '''
    cursor.execute(query, params + [per_page, offset])
    students = [dict(row) for row in cursor.fetchall()]
    conn.close()

    total_pages = (total_count + per_page - 1) // per_page

    return jsonify({
        'success': True,
        'students': students,
        'pagination': {
            'page': page,
            'per_page': per_page,
            'total_count': total_count,
            'total_pages': total_pages
        }
    })

@app.route('/api/students/pending', methods=['GET'])
@login_required
@role_required('super_admin', 'secretary')
def get_pending_students():
    """Get pending students for approval"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT s.*, 
               u.email, u.first_name, u.middle_name, u.last_name, u.phone,
               c.course_name, c.course_code
        FROM students s
        JOIN users u ON s.user_id = u.id
        JOIN courses c ON s.course_id = c.id
        WHERE s.enrollment_status = 'pending'
        ORDER BY s.created_at DESC
    ''')
    students = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'students': students})

@app.route('/api/students/<int:student_id>/approve', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary')
def approve_student(student_id):
    """Approve pending student"""
    data = request.json
    section_id = data.get('section_id')
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE students 
        SET enrollment_status = 'approved', section_id = ?
        WHERE id = ?
    ''', (section_id, student_id))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'student_approved', f"Approved student ID: {student_id}")
    
    return jsonify({'success': True, 'message': 'Student approved successfully'})

@app.route('/api/students/<int:student_id>/reject', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary')
def reject_student(student_id):
    """Reject pending student"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM students WHERE id = ? AND enrollment_status = "pending"', (student_id,))
    cursor.execute('DELETE FROM users WHERE id = (SELECT user_id FROM students WHERE id = ?)', (student_id,))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'student_rejected', f"Rejected student ID: {student_id}")
    
    return jsonify({'success': True, 'message': 'Student rejected'})

@app.route('/api/students', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary')
def create_student():
    """Create new student (by admin/secretary)"""
    data = request.json
    
    # Validate required fields
    required_fields = ['email', 'first_name', 'last_name', 'password', 'student_number', 'course_id', 'year_level']
    for field in required_fields:
        if not data.get(field):
            return jsonify({'success': False, 'message': f'{field} is required'}), 400
    
    if data['password'] != data.get('confirm_password'):
        return jsonify({'success': False, 'message': 'Passwords do not match'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    try:
        # Create user account
        password_hash = hash_password(data['password'])
        cursor.execute('''
            INSERT INTO users (email, password_hash, user_type, first_name, middle_name, last_name, phone)
            VALUES (?, ?, 'student', ?, ?, ?, ?)
        ''', (data['email'], password_hash, data['first_name'], data.get('middle_name'), 
              data['last_name'], data.get('phone')))
        
        user_id = cursor.lastrowid
        
        # Create student record
        cursor.execute('''
            INSERT INTO students (user_id, student_number, course_id, year_level, section_id, enrollment_status)
            VALUES (?, ?, ?, ?, ?, 'approved')
        ''', (user_id, data['student_number'], data['course_id'], data['year_level'], data.get('section_id')))
        
        student_id = cursor.lastrowid
        conn.commit()
        conn.close()
        
        log_activity(session['user_id'], 'student_created', f"Created student: {data['student_number']}")
        
        return jsonify({
            'success': True,
            'message': 'Student created successfully',
            'student_id': student_id
        })
    except sqlite3.IntegrityError as e:
        conn.close()
        if 'email' in str(e):
            return jsonify({'success': False, 'message': 'Email already exists'}), 400
        elif 'student_number' in str(e):
            return jsonify({'success': False, 'message': 'Student number already exists'}), 400
        return jsonify({'success': False, 'message': 'Database error'}), 400

@app.route('/api/students/<int:student_id>', methods=['PUT'])
@login_required
@role_required('super_admin', 'secretary')
def update_student(student_id):
    """Update student information"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Update user info
    cursor.execute('SELECT user_id FROM students WHERE id = ?', (student_id,))
    result = cursor.fetchone()
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Student not found'}), 404
    
    user_id = result['user_id']
    
    cursor.execute('''
        UPDATE users
        SET email = ?, first_name = ?, middle_name = ?, last_name = ?, phone = ?
        WHERE id = ?
    ''', (data.get('email'), data.get('first_name'), data.get('middle_name'),
          data.get('last_name'), data.get('phone'), user_id))

    # Update password if provided
    if data.get('password') and data.get('password').strip():
        password_hash = hash_password(data.get('password'))
        cursor.execute('UPDATE users SET password_hash = ? WHERE id = ?', (password_hash, user_id))

    # Update student info
    cursor.execute('''
        UPDATE students 
        SET student_number = ?, course_id = ?, year_level = ?, section_id = ?, enrollment_status = ?
        WHERE id = ?
    ''', (data.get('student_number'), data.get('course_id'), data.get('year_level'), 
          data.get('section_id'), data.get('enrollment_status'), student_id))
    
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'student_updated', f"Updated student ID: {student_id}")
    
    return jsonify({'success': True, 'message': 'Student updated successfully'})

@app.route('/api/students/<int:student_id>', methods=['DELETE'])
@login_required
@role_required('super_admin', 'secretary')
def delete_student(student_id):
    """Delete student"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT user_id FROM students WHERE id = ?', (student_id,))
    result = cursor.fetchone()
    
    if result:
        user_id = result['user_id']
        cursor.execute('DELETE FROM students WHERE id = ?', (student_id,))
        cursor.execute('DELETE FROM users WHERE id = ?', (user_id,))
        conn.commit()
    
    conn.close()
    
    log_activity(session['user_id'], 'student_deleted', f"Deleted student ID: {student_id}")
    
    return jsonify({'success': True, 'message': 'Student deleted successfully'})

# ============================================================================
# SUBJECT MANAGEMENT ROUTES
# ============================================================================

@app.route('/api/subjects', methods=['GET'])
@login_required
def get_subjects():
    """Get all subjects"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT s.*,
               COUNT(DISTINCT sch.id) as schedule_count
        FROM subjects s
        LEFT JOIN schedules sch ON s.id = sch.subject_id
        GROUP BY s.id
        ORDER BY s.subject_code
    ''')
    subjects = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'subjects': subjects})

@app.route('/api/subjects', methods=['POST'])
@login_required
@role_required('super_admin')
def create_subject():
    """Create new subject"""
    data = request.json
    
    if not data.get('subject_code') or not data.get('subject_name'):
        return jsonify({'success': False, 'message': 'Subject code and name required'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    try:
        cursor.execute('''
            INSERT INTO subjects (subject_code, subject_name, units, description)
            VALUES (?, ?, ?, ?)
        ''', (data['subject_code'], data['subject_name'], data['units'], data.get('description')))
        conn.commit()
        subject_id = cursor.lastrowid
        conn.close()
        
        log_activity(session['user_id'], 'subject_created', f"Created subject: {data['subject_code']}")
        
        return jsonify({
            'success': True,
            'message': 'Subject created successfully',
            'subject_id': subject_id
        })
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({'success': False, 'message': 'Subject code already exists'}), 400

@app.route('/api/subjects/<int:subject_id>', methods=['GET'])
@login_required
def get_subject(subject_id):
    """Get subject details"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT * FROM subjects WHERE id = ?', (subject_id,))
    subject = cursor.fetchone()
    conn.close()

    if not subject:
        return jsonify({'success': False, 'message': 'Subject not found'}), 404

    return jsonify({'success': True, 'subject': dict(subject)})

@app.route('/api/subjects/<int:subject_id>', methods=['PUT'])
@login_required
@role_required('super_admin')
def update_subject(subject_id):
    """Update subject"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE subjects 
        SET subject_code = ?, subject_name = ?, units = ?, description = ?
        WHERE id = ?
    ''', (data.get('subject_code'), data.get('subject_name'), data.get('units'), 
          data.get('description'), subject_id))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'subject_updated', f"Updated subject ID: {subject_id}")
    
    return jsonify({'success': True, 'message': 'Subject updated successfully'})

@app.route('/api/subjects/<int:subject_id>', methods=['DELETE'])
@login_required
@role_required('super_admin')
def delete_subject(subject_id):
    """Delete subject"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM subjects WHERE id = ?', (subject_id,))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'subject_deleted', f"Deleted subject ID: {subject_id}")
    
    return jsonify({'success': True, 'message': 'Subject deleted successfully'})

# ============================================================================
# SECRETARY MANAGEMENT ROUTES
# ============================================================================

@app.route('/api/secretary', methods=['GET'])
@login_required
@role_required('super_admin')
def get_secretaries():
    """Get all secretaries"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT s.*, 
               u.email, u.first_name, u.middle_name, u.last_name, u.phone, u.is_active
        FROM secretary s
        JOIN users u ON s.user_id = u.id
        ORDER BY u.last_name, u.first_name
    ''')
    secretaries = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'secretaries': secretaries})

@app.route('/api/secretary/<int:secretary_id>', methods=['GET'])
@login_required
@role_required('super_admin')
def get_secretary(secretary_id):
    """Get a single secretary by ID"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT s.*, 
               u.email, u.first_name, u.middle_name, u.last_name, u.phone, u.is_active
        FROM secretary s
        JOIN users u ON s.user_id = u.id
        WHERE s.id = ?
    ''', (secretary_id,))
    secretary = cursor.fetchone()
    conn.close()
    
    if not secretary:
        return jsonify({'success': False, 'message': 'Secretary not found'}), 404
    
    return jsonify({'success': True, 'secretary': dict(secretary)})

@app.route('/api/secretary', methods=['POST'])
@login_required
@role_required('super_admin')
def create_secretary():
    """Create new secretary"""
    data = request.json
    
    if not data.get('email') or not data.get('first_name') or not data.get('last_name') or not data.get('password'):
        return jsonify({'success': False, 'message': 'Required fields missing'}), 400
    
    if data['password'] != data.get('confirm_password'):
        return jsonify({'success': False, 'message': 'Passwords do not match'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    try:
        # Create user account
        password_hash = hash_password(data['password'])
        cursor.execute('''
            INSERT INTO users (email, password_hash, user_type, first_name, middle_name, last_name, phone)
            VALUES (?, ?, 'secretary', ?, ?, ?, ?)
        ''', (data['email'], password_hash, data['first_name'], data.get('middle_name'), 
              data['last_name'], data.get('phone')))
        
        user_id = cursor.lastrowid
        
        # Create secretary record
        cursor.execute('''
            INSERT INTO secretary (user_id, employee_id)
            VALUES (?, ?)
        ''', (user_id, data.get('employee_id')))
        
        secretary_id = cursor.lastrowid
        
        conn.commit()
        conn.close()
        
        log_activity(session['user_id'], 'secretary_created', f"Created secretary: {data['email']}")
        
        return jsonify({
            'success': True,
            'message': 'Secretary created successfully',
            'secretary_id': secretary_id
        })
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({'success': False, 'message': 'Email already exists'}), 400

@app.route('/api/secretary/<int:secretary_id>', methods=['PUT'])
@login_required
@role_required('super_admin')
def update_secretary(secretary_id):
    """Update secretary"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Get user_id
    cursor.execute('SELECT user_id FROM secretary WHERE id = ?', (secretary_id,))
    result = cursor.fetchone()
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Secretary not found'}), 404
    
    user_id = result['user_id']
    
    # Update user info
    cursor.execute('''
        UPDATE users
        SET email = ?, first_name = ?, middle_name = ?, last_name = ?, phone = ?
        WHERE id = ?
    ''', (data.get('email'), data.get('first_name'), data.get('middle_name'),
          data.get('last_name'), data.get('phone'), user_id))

    # Update password if provided
    if data.get('password') and data.get('password').strip():
        password_hash = hash_password(data.get('password'))
        cursor.execute('UPDATE users SET password_hash = ? WHERE id = ?', (password_hash, user_id))

    # Update secretary info
    cursor.execute('''
        UPDATE secretary SET employee_id = ? WHERE id = ?
    ''', (data.get('employee_id'), secretary_id))
    
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'secretary_updated', f"Updated secretary ID: {secretary_id}")
    
    return jsonify({'success': True, 'message': 'Secretary updated successfully'})

@app.route('/api/secretary/<int:secretary_id>', methods=['DELETE'])
@login_required
@role_required('super_admin')
def delete_secretary(secretary_id):
    """Delete secretary"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get user_id
    cursor.execute('SELECT user_id FROM secretary WHERE id = ?', (secretary_id,))
    result = cursor.fetchone()
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Secretary not found'}), 404
    
    user_id = result['user_id']
    
    # Delete secretary record and user account
    cursor.execute('DELETE FROM secretary WHERE id = ?', (secretary_id,))
    cursor.execute('DELETE FROM users WHERE id = ?', (user_id,))
    
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'secretary_deleted', f"Deleted secretary ID: {secretary_id}")
    
    return jsonify({'success': True, 'message': 'Secretary deleted successfully'})

# ============================================================================
# FACULTY MANAGEMENT ROUTES
# ============================================================================

@app.route('/api/faculty', methods=['GET'])
@login_required
@role_required('super_admin')
def get_faculty():
    """Get all faculty members"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT f.*, 
               u.email, u.first_name, u.middle_name, u.last_name, u.phone, u.is_active,
               COUNT(DISTINCT fs.subject_id) as assigned_subjects_count,
               COUNT(DISTINCT s.id) as advising_sections_count
        FROM faculty f
        JOIN users u ON f.user_id = u.id
        LEFT JOIN faculty_subjects fs ON f.id = fs.faculty_id
        LEFT JOIN sections s ON u.id = s.adviser_id
        GROUP BY f.id
        ORDER BY u.last_name, u.first_name
    ''')
    faculty = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'faculty': faculty})

@app.route('/api/faculty', methods=['POST'])
@login_required
@role_required('super_admin')
def create_faculty():
    """Create new faculty member"""
    data = request.json
    
    if not data.get('email') or not data.get('first_name') or not data.get('last_name') or not data.get('password'):
        return jsonify({'success': False, 'message': 'Required fields missing'}), 400
    
    if data['password'] != data.get('confirm_password'):
        return jsonify({'success': False, 'message': 'Passwords do not match'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    try:
        # Create user account
        password_hash = hash_password(data['password'])
        cursor.execute('''
            INSERT INTO users (email, password_hash, user_type, first_name, middle_name, last_name, phone)
            VALUES (?, ?, 'faculty', ?, ?, ?, ?)
        ''', (data['email'], password_hash, data['first_name'], data.get('middle_name'), 
              data['last_name'], data.get('phone')))
        
        user_id = cursor.lastrowid
        
        # Create faculty record
        cursor.execute('''
            INSERT INTO faculty (user_id, employee_id)
            VALUES (?, ?)
        ''', (user_id, data.get('employee_id')))
        
        faculty_id = cursor.lastrowid
        
        # Assign subjects if provided
        if data.get('assigned_subjects'):
            for subject_id in data['assigned_subjects']:
                cursor.execute('''
                    INSERT INTO faculty_subjects (faculty_id, subject_id)
                    VALUES (?, ?)
                ''', (faculty_id, subject_id))
        
        conn.commit()
        conn.close()
        
        log_activity(session['user_id'], 'faculty_created', f"Created faculty: {data['email']}")
        
        return jsonify({
            'success': True,
            'message': 'Faculty created successfully',
            'faculty_id': faculty_id
        })
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({'success': False, 'message': 'Email already exists'}), 400

@app.route('/api/faculty/<int:faculty_id>', methods=['PUT'])
@login_required
@role_required('super_admin')
def update_faculty(faculty_id):
    """Update faculty member"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    
    # Get user_id
    cursor.execute('SELECT user_id FROM faculty WHERE id = ?', (faculty_id,))
    result = cursor.fetchone()
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Faculty not found'}), 404
    
    user_id = result['user_id']
    
    # Update user info
    cursor.execute('''
        UPDATE users
        SET email = ?, first_name = ?, middle_name = ?, last_name = ?, phone = ?
        WHERE id = ?
    ''', (data.get('email'), data.get('first_name'), data.get('middle_name'),
          data.get('last_name'), data.get('phone'), user_id))

    # Update password if provided
    if data.get('password') and data.get('password').strip():
        password_hash = hash_password(data.get('password'))
        cursor.execute('UPDATE users SET password_hash = ? WHERE id = ?', (password_hash, user_id))

    # Update faculty info
    cursor.execute('''
        UPDATE faculty SET employee_id = ? WHERE id = ?
    ''', (data.get('employee_id'), faculty_id))
    
    # Update assigned subjects
    if 'assigned_subjects' in data:
        cursor.execute('DELETE FROM faculty_subjects WHERE faculty_id = ?', (faculty_id,))
        for subject_id in data['assigned_subjects']:
            cursor.execute('''
                INSERT INTO faculty_subjects (faculty_id, subject_id)
                VALUES (?, ?)
            ''', (faculty_id, subject_id))
    
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'faculty_updated', f"Updated faculty ID: {faculty_id}")
    
    return jsonify({'success': True, 'message': 'Faculty updated successfully'})

@app.route('/api/faculty/<int:faculty_id>', methods=['DELETE'])
@login_required
@role_required('super_admin')
def delete_faculty(faculty_id):
    """Delete faculty member"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT user_id FROM faculty WHERE id = ?', (faculty_id,))
    result = cursor.fetchone()
    
    if result:
        user_id = result['user_id']
        cursor.execute('DELETE FROM faculty WHERE id = ?', (faculty_id,))
        cursor.execute('DELETE FROM users WHERE id = ?', (user_id,))
        conn.commit()
    
    conn.close()
    
    log_activity(session['user_id'], 'faculty_deleted', f"Deleted faculty ID: {faculty_id}")
    
    return jsonify({'success': True, 'message': 'Faculty deleted successfully'})

@app.route('/api/faculty/<int:faculty_id>/subjects', methods=['GET'])
@login_required
def get_faculty_subjects(faculty_id):
    """Get subjects assigned to faculty"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT s.*, fs.assigned_at
        FROM subjects s
        JOIN faculty_subjects fs ON s.id = fs.subject_id
        WHERE fs.faculty_id = ?
        ORDER BY s.subject_code
    ''', (faculty_id,))
    subjects = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'subjects': subjects})

@app.route('/api/faculty/my-subjects', methods=['GET'])
@login_required
@role_required('faculty')
def get_faculty_my_subjects():
    """Get current faculty's assigned subjects with schedule and enrollment info"""
    conn = get_db()
    cursor = conn.cursor()

    # Get faculty_id
    cursor.execute('SELECT id FROM faculty WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()

    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Faculty record not found'}), 404

    faculty_id = result['id']

    # Get subjects with schedule information
    cursor.execute('''
        SELECT s.id, s.subject_code, s.subject_name, s.units, s.description,
               sch.day_of_week, sch.start_time, sch.end_time, sch.room_code,
               sec.section_name, sec.year_level,
               c.course_name, c.course_code,
               COUNT(DISTINCT ss.student_id) as enrolled_students
        FROM faculty_subjects fs
        JOIN subjects s ON fs.subject_id = s.id
        LEFT JOIN schedules sch ON s.id = sch.subject_id AND sch.faculty_id = fs.faculty_id
        LEFT JOIN sections sec ON sch.section_id = sec.id
        LEFT JOIN courses c ON sec.course_id = c.id
        LEFT JOIN student_subjects ss ON sch.id = ss.schedule_id AND ss.enrollment_status = 'approved'
        WHERE fs.faculty_id = ?
        GROUP BY s.id, sch.id
        ORDER BY s.subject_code, sch.day_of_week
    ''', (faculty_id,))

    subjects = [dict(row) for row in cursor.fetchall()]
    conn.close()

    return jsonify({'success': True, 'subjects': subjects})

@app.route('/api/faculty/my-schedules', methods=['GET'])
@login_required
@role_required('faculty')
def get_faculty_my_schedules():
    """Get current faculty's scheduled classes"""
    conn = get_db()
    cursor = conn.cursor()

    # Get faculty_id
    cursor.execute('SELECT id FROM faculty WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()

    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Faculty record not found'}), 404

    faculty_id = result['id']

    # Get schedules for faculty - match subjects assigned to faculty and their schedules
    cursor.execute('''
        SELECT sch.id, sch.day_of_week, sch.start_time, sch.end_time, sch.room_code,
               s.subject_code, s.subject_name, s.units,
               sec.section_name, sec.year_level,
               c.course_name, c.course_code
        FROM faculty_subjects fs
        JOIN subjects s ON fs.subject_id = s.id
        LEFT JOIN schedules sch ON s.id = sch.subject_id AND sch.faculty_id = fs.faculty_id
        LEFT JOIN sections sec ON sch.section_id = sec.id
        LEFT JOIN courses c ON sec.course_id = c.id
        WHERE fs.faculty_id = ? AND sch.id IS NOT NULL
        ORDER BY sch.day_of_week, sch.start_time
    ''', (faculty_id,))

    schedules = [dict(row) for row in cursor.fetchall()]
    conn.close()

    return jsonify({'success': True, 'schedules': schedules})

# ============================================================================
# SCHEDULE MANAGEMENT ROUTES
# ============================================================================

@app.route('/api/schedules', methods=['GET'])
@login_required
def get_schedules():
    """Get all schedules"""
    subject_id = request.args.get('subject_id')
    faculty_id = request.args.get('faculty_id')
    section_id = request.args.get('section_id')
    semester = request.args.get('semester')
    school_year = request.args.get('school_year')
    
    conn = get_db()
    cursor = conn.cursor()
    
    query = '''
        SELECT sch.*,
               sub.subject_code, sub.subject_name, sub.units,
               u.first_name || ' ' || u.last_name as faculty_name,
               sec.section_name, sec.year_level,
               c.course_name, c.course_code,
               COUNT(DISTINCT ss.student_id) as enrolled_students
        FROM schedules sch
        JOIN subjects sub ON sch.subject_id = sub.id
        JOIN faculty f ON sch.faculty_id = f.id
        JOIN users u ON f.user_id = u.id
        JOIN sections sec ON sch.section_id = sec.id
        JOIN courses c ON sec.course_id = c.id
        LEFT JOIN student_subjects ss ON sch.id = ss.schedule_id AND ss.enrollment_status = 'approved'
        WHERE 1=1
    '''
    params = []
    
    if subject_id:
        query += ' AND sch.subject_id = ?'
        params.append(subject_id)
    
    if faculty_id:
        query += ' AND sch.faculty_id = ?'
        params.append(faculty_id)
    
    if section_id:
        query += ' AND sch.section_id = ?'
        params.append(section_id)
    
    if semester:
        query += ' AND sch.semester = ?'
        params.append(semester)
    
    if school_year:
        query += ' AND sch.school_year = ?'
        params.append(school_year)
    
    query += ' GROUP BY sch.id ORDER BY sch.day_of_week, sch.start_time'
    
    cursor.execute(query, params)
    schedules = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'schedules': schedules})

@app.route('/api/schedules', methods=['POST'])
@login_required
@role_required('super_admin')
def create_schedule():
    """Create new schedule"""
    data = request.json
    
    required = ['subject_id', 'faculty_id', 'section_id', 'room_code', 'day_of_week', 
                'start_time', 'end_time', 'semester', 'school_year', 'year_level']
    
    for field in required:
        if field not in data:
            return jsonify({'success': False, 'message': f'{field} is required'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute('''
        INSERT INTO schedules (subject_id, faculty_id, section_id, room_code, day_of_week,
                             start_time, end_time, semester, school_year, year_level)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    ''', (data['subject_id'], data['faculty_id'], data['section_id'], data['room_code'],
          data['day_of_week'], data['start_time'], data['end_time'], data['semester'],
          data['school_year'], data['year_level']))
    
    schedule_id = cursor.lastrowid
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'schedule_created', f"Created schedule ID: {schedule_id}")
    
    return jsonify({
        'success': True,
        'message': 'Schedule created successfully',
        'schedule_id': schedule_id
    })

@app.route('/api/schedules/<int:schedule_id>', methods=['GET'])
@login_required
def get_schedule(schedule_id):
    """Get single schedule details"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT s.*,
               sub.subject_code, sub.subject_name,
               sec.section_name,
               c.course_code, c.course_name,
               u.first_name || ' ' || u.last_name as faculty_name
        FROM schedules s
        JOIN subjects sub ON s.subject_id = sub.id
        JOIN sections sec ON s.section_id = sec.id
        JOIN courses c ON sec.course_id = c.id
        JOIN faculty f ON s.faculty_id = f.id
        JOIN users u ON f.user_id = u.id
        WHERE s.id = ?
    ''', (schedule_id,))
    schedule = cursor.fetchone()
    conn.close()

    if not schedule:
        return jsonify({'success': False, 'message': 'Schedule not found'}), 404

    return jsonify({'success': True, 'schedule': dict(schedule)})

@app.route('/api/schedules/<int:schedule_id>', methods=['PUT'])
@login_required
@role_required('super_admin')
def update_schedule(schedule_id):
    """Update schedule"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE schedules 
        SET subject_id = ?, faculty_id = ?, section_id = ?, room_code = ?,
            day_of_week = ?, start_time = ?, end_time = ?, semester = ?,
            school_year = ?, year_level = ?
        WHERE id = ?
    ''', (data.get('subject_id'), data.get('faculty_id'), data.get('section_id'),
          data.get('room_code'), data.get('day_of_week'), data.get('start_time'),
          data.get('end_time'), data.get('semester'), data.get('school_year'),
          data.get('year_level'), schedule_id))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'schedule_updated', f"Updated schedule ID: {schedule_id}")
    
    return jsonify({'success': True, 'message': 'Schedule updated successfully'})

@app.route('/api/schedules/<int:schedule_id>', methods=['DELETE'])
@login_required
@role_required('super_admin')
def delete_schedule(schedule_id):
    """Delete schedule"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM schedules WHERE id = ?', (schedule_id,))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'schedule_deleted', f"Deleted schedule ID: {schedule_id}")
    
    return jsonify({'success': True, 'message': 'Schedule deleted successfully'})

# ============================================================================
# STUDENT SUBJECT ENROLLMENT ROUTES
# ============================================================================

@app.route('/api/student-subjects/enroll', methods=['POST'])
@login_required
def enroll_subject():
    """Student enrolls in a subject (requires approval)"""
    data = request.json
    schedule_id = data.get('schedule_id')
    
    # Get student_id from current user
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id FROM students WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()
    
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Student record not found'}), 404
    
    student_id = result['id']
    
    try:
        cursor.execute('''
            INSERT INTO student_subjects (student_id, schedule_id, enrollment_status)
            VALUES (?, ?, 'pending')
        ''', (student_id, schedule_id))
        conn.commit()
        conn.close()
        
        log_activity(session['user_id'], 'subject_enrollment_requested', f"Requested enrollment in schedule ID: {schedule_id}")
        
        return jsonify({
            'success': True,
            'message': 'Enrollment request submitted. Waiting for approval.'
        })
    except sqlite3.IntegrityError:
        conn.close()
        return jsonify({'success': False, 'message': 'Already enrolled in this subject'}), 400

@app.route('/api/student-subjects/pending', methods=['GET'])
@login_required
@role_required('super_admin', 'secretary')
def get_pending_enrollments():
    """Get pending subject enrollments grouped by student with pagination and filters"""
    conn = get_db()
    cursor = conn.cursor()

    # Get parameters
    page = int(request.args.get('page', 1))
    per_page = int(request.args.get('per_page', 10))
    search = request.args.get('search', '').strip()
    sort_by = request.args.get('sort_by', 'earliest_request')

    offset = (page - 1) * per_page

    # Build WHERE clause for search
    where_clause = "WHERE ss.enrollment_status = 'pending'"
    params = []

    if search:
        where_clause += " AND (s.student_number LIKE ? OR u.first_name LIKE ? OR u.last_name LIKE ?)"
        search_param = f'%{search}%'
        params.extend([search_param, search_param, search_param])

    # Build ORDER BY clause
    order_map = {
        'earliest_request': 'MIN(ss.enrolled_at) DESC',
        'student_number': 's.student_number ASC',
        'last_name': 'u.last_name ASC'
    }
    order_by = order_map.get(sort_by, 'MIN(ss.enrolled_at) DESC')

    # Get total count
    count_query = f'''
        SELECT COUNT(DISTINCT s.id) as total
        FROM students s
        JOIN users u ON s.user_id = u.id
        JOIN student_subjects ss ON s.id = ss.student_id
        {where_clause}
    '''
    cursor.execute(count_query, params)
    total_count = cursor.fetchone()['total']

    # Get students with pagination
    query = f'''
        SELECT DISTINCT s.id as student_id, s.student_number,
               u.first_name, u.last_name,
               COUNT(ss.id) as pending_count,
               MIN(ss.enrolled_at) as earliest_request
        FROM students s
        JOIN users u ON s.user_id = u.id
        JOIN student_subjects ss ON s.id = ss.student_id
        {where_clause}
        GROUP BY s.id, s.student_number, u.first_name, u.last_name
        ORDER BY {order_by}
        LIMIT ? OFFSET ?
    '''
    cursor.execute(query, params + [per_page, offset])
    students = [dict(row) for row in cursor.fetchall()]

    conn.close()

    total_pages = (total_count + per_page - 1) // per_page

    return jsonify({
        'success': True,
        'students': students,
        'pagination': {
            'page': page,
            'per_page': per_page,
            'total_count': total_count,
            'total_pages': total_pages
        }
    })

@app.route('/api/student-subjects/pending/<int:student_id>', methods=['GET'])
@login_required
@role_required('super_admin', 'secretary')
def get_student_pending_enrollments(student_id):
    """Get pending enrollments for a specific student"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        SELECT sub.subject_code, sub.subject_name, sub.units,
               GROUP_CONCAT(ss.id) as enrollment_ids,
               GROUP_CONCAT(ss.enrolled_at) as enrolled_ats,
               GROUP_CONCAT(sec.section_name) as sections,
               GROUP_CONCAT(sch.day_of_week || ' ' || sch.start_time || '-' || sch.end_time) as schedules,
               GROUP_CONCAT(u.first_name || ' ' || u.last_name) as faculty_names
        FROM student_subjects ss
        JOIN schedules sch ON ss.schedule_id = sch.id
        JOIN subjects sub ON sch.subject_id = sub.id
        JOIN sections sec ON sch.section_id = sec.id
        JOIN faculty f ON sch.faculty_id = f.id
        JOIN users u ON f.user_id = u.id
        WHERE ss.student_id = ? AND ss.enrollment_status = 'pending'
        GROUP BY sub.id, sub.subject_code, sub.subject_name, sub.units
        ORDER BY sub.subject_code
    ''', (student_id,))
    enrollments = []
    for row in cursor.fetchall():
        enrollment = dict(row)
        # Split the grouped values
        enrollment['enrollment_ids'] = enrollment['enrollment_ids'].split(',') if enrollment['enrollment_ids'] else []
        enrollment['enrolled_ats'] = enrollment['enrolled_ats'].split(',') if enrollment['enrolled_ats'] else []
        enrollment['sections'] = enrollment['sections'].split(',') if enrollment['sections'] else []
        enrollment['schedules'] = enrollment['schedules'].split(',') if enrollment['schedules'] else []
        enrollment['faculty_names'] = enrollment['faculty_names'].split(',') if enrollment['faculty_names'] else []
        # Use the earliest enrollment date
        enrollment['enrolled_at'] = min(enrollment['enrolled_ats']) if enrollment['enrolled_ats'] else None
        enrollments.append(enrollment)
    conn.close()

    return jsonify({'success': True, 'enrollments': enrollments})

@app.route('/api/student-subjects/<int:enrollment_id>/approve', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary')
def approve_enrollment(enrollment_id):
    """Approve student subject enrollment"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE student_subjects 
        SET enrollment_status = 'approved', approved_by = ?, approved_at = CURRENT_TIMESTAMP
        WHERE id = ?
    ''', (session['user_id'], enrollment_id))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'enrollment_approved', f"Approved enrollment ID: {enrollment_id}")
    
    return jsonify({'success': True, 'message': 'Enrollment approved'})

@app.route('/api/student-subjects/<int:enrollment_id>/reject', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary')
def reject_enrollment(enrollment_id):
    """Reject student subject enrollment"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('''
        UPDATE student_subjects 
        SET enrollment_status = 'rejected', approved_by = ?, approved_at = CURRENT_TIMESTAMP
        WHERE id = ?
    ''', (session['user_id'], enrollment_id))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'enrollment_rejected', f"Rejected enrollment ID: {enrollment_id}")
    
    return jsonify({'success': True, 'message': 'Enrollment rejected'})

@app.route('/api/student-subjects/my-subjects', methods=['GET'])
@login_required
@role_required('student')
def get_my_subjects():
    """Get student's enrolled subjects"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id FROM students WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()
    
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Student record not found'}), 404
    
    student_id = result['id']
    
    cursor.execute('''
        SELECT sub.id, sub.subject_code, sub.subject_name, sub.units,
               GROUP_CONCAT(sch.day_of_week || ' ' || sch.start_time || '-' || sch.end_time) as schedules,
               GROUP_CONCAT(sec.section_name) as sections,
               GROUP_CONCAT(sch.room_code) as rooms,
               GROUP_CONCAT(u.first_name || ' ' || u.last_name) as faculty_names,
               GROUP_CONCAT(ss.enrollment_status) as enrollment_statuses,
               MIN(ss.enrolled_at) as enrolled_at
        FROM student_subjects ss
        JOIN schedules sch ON ss.schedule_id = sch.id
        JOIN subjects sub ON sch.subject_id = sub.id
        JOIN sections sec ON sch.section_id = sec.id
        JOIN faculty f ON sch.faculty_id = f.id
        JOIN users u ON f.user_id = u.id
        WHERE ss.student_id = ?
        GROUP BY sub.id, sub.subject_code, sub.subject_name, sub.units
        ORDER BY sub.subject_code
    ''', (student_id,))
    subjects = []
    for row in cursor.fetchall():
        subject = dict(row)
        # Split the grouped values
        subject['schedules'] = subject['schedules'].split(',') if subject['schedules'] else []
        subject['sections'] = subject['sections'].split(',') if subject['sections'] else []
        subject['faculty_names'] = subject['faculty_names'].split(',') if subject['faculty_names'] else []
        subject['enrollment_statuses'] = subject['enrollment_statuses'].split(',') if subject['enrollment_statuses'] else []
        subject['rooms'] = subject['rooms'].split(',') if subject['rooms'] else []
        # Combine for display
        subject['schedule'] = '; '.join(subject['schedules']) if subject['schedules'] else 'No schedule set'
        subject['section_name'] = '; '.join(subject['sections']) if subject['sections'] else 'N/A'
        subject['room_code'] = '; '.join(subject['rooms']) if subject['rooms'] else 'N/A'
        subject['faculty_name'] = '; '.join(subject['faculty_names']) if subject['faculty_names'] else 'N/A'
        # Use the first status as the overall status
        subject['enrollment_status'] = subject['enrollment_statuses'][0] if subject['enrollment_statuses'] else 'pending'
        subjects.append(subject)
    conn.close()
    
    return jsonify({'success': True, 'subjects': subjects})

@app.route('/api/student-subjects/drop', methods=['POST'])
@login_required
@role_required('student')
def drop_subject():
    """Student drops a subject (requires password confirmation)"""
    data = request.json
    subject_id = data.get('subject_id')
    password = data.get('password')

    if not subject_id or not password:
        return jsonify({'success': False, 'message': 'Subject ID and password required'}), 400

    # Verify password
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT password_hash FROM users WHERE id = ?', (session['user_id'],))
    user = cursor.fetchone()
    if not user or not verify_password(password, user['password_hash']):
        conn.close()
        return jsonify({'success': False, 'message': 'Incorrect Password'}), 400

    # Get student_id
    cursor.execute('SELECT id FROM students WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Student record not found'}), 404
    student_id = result['id']

    try:
        # Delete attendance records first
        cursor.execute('''
            DELETE FROM attendance
            WHERE student_id = ? AND schedule_id IN (
                SELECT id FROM schedules WHERE subject_id = ?
            )
        ''', (student_id, subject_id))

        # Delete enrollments
        cursor.execute('''
            DELETE FROM student_subjects
            WHERE student_id = ? AND schedule_id IN (
                SELECT id FROM schedules WHERE subject_id = ?
            )
        ''', (student_id, subject_id))

        conn.commit()
        conn.close()

        log_activity(session['user_id'], 'subject_dropped', f"Dropped subject ID: {subject_id}")

        return jsonify({'success': True, 'message': 'Subject dropped successfully'})

    except Exception as e:
        conn.rollback()
        conn.close()
        return jsonify({'success': False, 'message': 'Error dropping subject'}), 500

# ============================================================================
# FINGERPRINT MANAGEMENT ROUTES
# ============================================================================

@app.route('/api/fingerprint/device/status', methods=['GET'])
@login_required
def fingerprint_device_status():
    """Get fingerprint device status"""
    global device_connected
    return jsonify({
        'success': True,
        'connected': device_connected,
        'enabled': FINGERPRINT_ENABLED,
        'registered_count': len(students_cache)
    })

@app.route('/api/fingerprint/device/list', methods=['GET'])
def fingerprint_device_list():
    """List available fingerprint devices"""
    if not FINGERPRINT_ENABLED:
        return jsonify({'success': False, 'message': 'Fingerprint module not installed'}), 400

    try:
        zkfp2_temp = ZKFP2()
        zkfp2_temp.Init()
        count = zkfp2_temp.GetDeviceCount()
        devices = [{'id': i, 'name': f'Fingerprint Scanner {i+1}'} for i in range(count)]
        zkfp2_temp.Terminate()
        return jsonify({'success': True, 'devices': devices})
    except Exception as e:
        return jsonify({'success': False, 'message': str(e)})

@app.route('/api/fingerprint/device/connect', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary', 'faculty')
def fingerprint_device_connect():
    """Connect to fingerprint device"""
    global zkfp2, device_connected
    
    if not FINGERPRINT_ENABLED:
        return jsonify({'success': False, 'message': 'Fingerprint module not installed'}), 400
    
    if device_connected:
        return jsonify({'success': False, 'message': 'Device already connected'}), 400
    
    try:
        zkfp2 = ZKFP2()
        zkfp2.Init()
        device_count = zkfp2.GetDeviceCount()
        
        if device_count == 0:
            zkfp2.Terminate()
            zkfp2 = None
            return jsonify({'success': False, 'message': 'No fingerprint device found'}), 404
        
        zkfp2.OpenDevice(0)
        device_connected = True

        # Load all enrolled fingerprints from database
        load_fingerprints_from_db()
        # Load all templates to device database
        load_success = load_templates_to_device()

        return jsonify({
            'success': True,
            'message': 'Fingerprint device connected',
            'device_count': device_count,
            'loaded_count': len(students_cache)
        })
    except Exception as e:
        if zkfp2:
            try:
                zkfp2.Terminate()
            except:
                pass
            zkfp2 = None
        device_connected = False
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/fingerprint/device/disconnect', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary', 'faculty')
def fingerprint_device_disconnect():
    """Disconnect fingerprint device"""
    global zkfp2, device_connected
    
    if not device_connected:
        return jsonify({'success': False, 'message': 'Device not connected'}), 400
    
    try:
        zkfp2.CloseDevice()
        zkfp2.Terminate()
        zkfp2 = None
        device_connected = False
        
        return jsonify({'success': True, 'message': 'Device disconnected'})
    except Exception as e:
        zkfp2 = None
        device_connected = False
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/fingerprint/register/start', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary', 'faculty')
def register_start():
    global registration_templates, registration_student_id
    data = request.json or {}
    student_id = data.get('student_id')

    if not student_id:
        return jsonify({'success': False, 'message': 'Student ID is required'}), 400

    try:
        student_id = int(student_id)
    except (ValueError, TypeError):
        return jsonify({'success': False, 'message': 'Invalid student ID'}), 400

    # Check if student exists
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id FROM students WHERE id = ?', (student_id,))
    if not cursor.fetchone():
        conn.close()
        return jsonify({'success': False, 'message': 'Student not found'}), 404
    conn.close()

    registration_student_id = student_id
    registration_templates = []
    print(f"Registration started for student ID: {registration_student_id}")

    return jsonify({'success': True, 'message': 'Registration started', 'student_id': student_id})

@app.route('/api/fingerprint/register/add-template', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary', 'faculty')
def register_add_template():
    global registration_templates, zkfp2, device_connected

    if not device_connected:
        return jsonify({'success': False, 'message': 'Device not connected'}), 400

    try:
        zkfp2.Light('green')
        timeout = 10
        start_time = time.time()

        while time.time() - start_time < timeout:
            capture = zkfp2.AcquireFingerprint()
            if capture:
                tmp, img = capture
                registration_templates.append(tmp)
                zkfp2.Light('white')
                print(f"Template {len(registration_templates)}/3 captured")

                img_base64 = image_to_base64(img)

                return jsonify({
                    'success': True,
                    'message': f'Template {len(registration_templates)}/3 captured',
                    'count': len(registration_templates),
                    'image': img_base64
                })
            time.sleep(0.1)

        zkfp2.Light('red')
        return jsonify({'success': False, 'message': 'Timeout: No fingerprint detected'}), 408
    except Exception as e:
        zkfp2.Light('red')
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/fingerprint/register/complete', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary', 'faculty')
def register_complete():
    global registration_templates, registration_student_id, students_cache, zkfp2

    student_id = registration_student_id

    if not student_id:
        return jsonify({'success': False, 'message': 'Registration student ID not found. Please start registration again.'}), 400

    if len(registration_templates) < 3:
        return jsonify({'success': False, 'message': f'Need 3 templates to complete registration (have {len(registration_templates)})'}), 400

    try:
        # Merge templates
        print("Merging 3 templates...")
        regTemp, regTempLen = zkfp2.DBMerge(*registration_templates)
        print(f"Merged template size: {len(regTemp)} bytes")

        # Convert template to hex string
        # Handle both bytes and System.Byte[] types
        if isinstance(regTemp, bytes):
            hex_string = regTemp.hex()
        else:
            # Convert System.Byte[] to bytes first
            hex_string = bytes(regTemp).hex()

        # Update device database - clear and reload all templates
        print("Updating device database...")
        print("Clearing device database...")
        zkfp2.DBClear()
        print("Reloading all templates from cache...")

        loaded_count = 0
        for sid, data in students_cache.items():
            if sid == student_id:
                # Use the new template for this student
                try:
                    zkfp2.DBAdd(sid, regTemp)
                    loaded_count += 1
                    print(f"Loaded updated template for student ID={sid}")
                except Exception as e:
                    print(f"Failed to load updated template for ID={sid}: {e}")
            else:
                # Use existing template
                try:
                    zkfp2.DBAdd(sid, data['template'])
                    loaded_count += 1
                    print(f"Loaded existing template for student ID={sid}")
                except Exception as e:
                    print(f"Failed to load existing template for ID={sid}: {e}")

        print(f"Successfully loaded {loaded_count} templates to device")

        # Save to database
        print("Saving to database...")
        conn = get_db()
        cursor = conn.cursor()
        cursor.execute('''
            UPDATE students
            SET fingerprint_enrolled = 1, fingerprint_template = ?
            WHERE id = ?
        ''', (hex_string, student_id))
        conn.commit()
        conn.close()

        # Update local cache
        students_cache[student_id] = {
            'template': regTemp
        }

        # Clear registration data
        registration_templates = []
        registration_student_id = None

        # Light feedback
        zkfp2.Light('green')
        time.sleep(0.5)
        zkfp2.Light('white')

        log_activity(session['user_id'], 'fingerprint_enrolled', f"Enrolled fingerprint for student ID: {student_id}")

        return jsonify({
            'success': True,
            'message': 'Fingerprint registered successfully',
            'student_id': student_id
        })
    except Exception as e:
        print(f"Registration failed: {e}")
        import traceback
        traceback.print_exc()
        registration_templates = []
        registration_student_id = None
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/fingerprint/delete/<int:student_id>', methods=['DELETE'])
@login_required
@role_required('super_admin', 'secretary', 'faculty')
def delete_fingerprint(student_id):
    """Delete student fingerprint"""
    global zkfp2, device_connected

    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT fingerprint_template FROM students WHERE id = ?', (student_id,))
    result = cursor.fetchone()

    if not result or not result['fingerprint_template']:
        conn.close()
        return jsonify({'success': False, 'message': 'No fingerprint enrolled'}), 404

    # Delete from device if connected
    if device_connected and zkfp2:
        try:
            zkfp2.DBDel(student_id)
        except:
            pass

    # Delete from database
    cursor.execute('''
        UPDATE students
        SET fingerprint_enrolled = 0, fingerprint_template = NULL
        WHERE id = ?
    ''', (student_id,))
    conn.commit()
    conn.close()

    # Update cache
    global students_cache
    if student_id in students_cache:
        del students_cache[student_id]

    # Reload device database to ensure consistency
    if device_connected and zkfp2:
        try:
            load_templates_to_device()
            print("Device database reloaded after delete")
        except Exception as e:
            print(f"Warning: Failed to reload device database: {e}")

    log_activity(session['user_id'], 'fingerprint_deleted', f"Deleted fingerprint for student ID: {student_id}")

    return jsonify({'success': True, 'message': 'Fingerprint deleted successfully'})

# ============================================================================
# ATTENDANCE ROUTES
# ============================================================================

@app.route('/api/attendance/mark', methods=['POST'])
@login_required
@role_required('faculty')
def mark_attendance():
    """Faculty marks attendance using fingerprint"""
    global zkfp2, device_connected
    
    data = request.json
    schedule_id = data.get('schedule_id')
    
    if not device_connected:
        return jsonify({'success': False, 'message': 'Fingerprint device not connected'}), 400
    
    try:
        zkfp2.Light('green')
        timeout = 10
        start_time = datetime.now()
        
        while (datetime.now() - start_time).seconds < timeout:
            capture = zkfp2.AcquireFingerprint()
            if capture:
                tmp, img = capture
                fingerprint_id, score = zkfp2.DBIdentify(tmp)
                
                if fingerprint_id > 0:
                    # Find student
                    conn = get_db()
                    cursor = conn.cursor()
                    cursor.execute('''
                        SELECT s.id, s.student_number,
                               u.first_name || ' ' || u.last_name as name
                        FROM students s
                        JOIN users u ON s.user_id = u.id
                        WHERE s.fingerprint_id = ?
                    ''', (fingerprint_id,))
                    student = cursor.fetchone()
                    
                    if not student:
                        conn.close()
                        zkfp2.Light('red')
                        return jsonify({
                            'success': False,
                            'message': 'Fingerprint recognized but student not found'
                        }), 404
                    
                    student_id = student['id']
                    
                    # Check if student is enrolled in this schedule
                    cursor.execute('''
                        SELECT id FROM student_subjects 
                        WHERE student_id = ? AND schedule_id = ? AND enrollment_status = 'approved'
                    ''', (student_id, schedule_id))
                    
                    if not cursor.fetchone():
                        conn.close()
                        zkfp2.Light('red')
                        return jsonify({
                            'success': False,
                            'message': f'{student["name"]} is not enrolled in this subject'
                        }), 400
                    
                    # Mark attendance
                    today = datetime.now().date()
                    current_time = datetime.now().time()
                    
                    # Determine status (present/late) - you can customize this logic
                    # For now, assume late if after 15 minutes of start time
                    cursor.execute('SELECT start_time FROM schedules WHERE id = ?', (schedule_id,))
                    schedule = cursor.fetchone()
                    
                    status = 'present'
                    # Simple late logic (you can enhance this)
                    
                    try:
                        cursor.execute('''
                            INSERT INTO attendance (student_id, schedule_id, date, time_in, status)
                            VALUES (?, ?, ?, ?, ?)
                        ''', (student_id, schedule_id, today, current_time, status))
                        conn.commit()
                        
                        zkfp2.Light('green')
                        
                        log_activity(session['user_id'], 'attendance_marked', 
                                   f"Marked attendance for {student['name']}")
                        
                        conn.close()
                        
                        return jsonify({
                            'success': True,
                            'message': f'Attendance marked for {student["name"]}',
                            'student': dict(student),
                            'status': status,
                            'time_in': current_time.strftime('%H:%M:%S')
                        })
                    except sqlite3.IntegrityError:
                        # Already marked today
                        cursor.execute('''
                            UPDATE attendance 
                            SET time_out = ?, status = ?
                            WHERE student_id = ? AND schedule_id = ? AND date = ?
                        ''', (current_time, status, student_id, schedule_id, today))
                        conn.commit()
                        conn.close()
                        
                        zkfp2.Light('green')
                        
                        return jsonify({
                            'success': True,
                            'message': f'Time out marked for {student["name"]}',
                            'student': dict(student),
                            'time_out': current_time.strftime('%H:%M:%S')
                        })
                else:
                    zkfp2.Light('red')
                    return jsonify({
                        'success': False,
                        'message': 'Fingerprint not recognized'
                    }), 404
        
        zkfp2.Light('red')
        return jsonify({'success': False, 'message': 'Timeout: No fingerprint detected'}), 408
    except Exception as e:
        zkfp2.Light('red')
        return jsonify({'success': False, 'message': str(e)}), 500

@app.route('/api/attendance/batch', methods=['POST'])
@login_required
@role_required('faculty')
def batch_mark_attendance():
    """Batch mark attendance for multiple students"""
    data = request.json
    records = data.get('records', [])

    if not records:
        return jsonify({'success': False, 'message': 'No attendance records provided'}), 400

    conn = get_db()
    cursor = conn.cursor()

    # Verify faculty owns the schedule
    schedule_id = records[0]['schedule_id']
    cursor.execute('SELECT id FROM schedules WHERE id = ? AND faculty_id = (SELECT id FROM faculty WHERE user_id = ?)',
                   (schedule_id, session['user_id']))
    if not cursor.fetchone():
        conn.close()
        return jsonify({'success': False, 'message': 'Unauthorized access to schedule'}), 403

    success_count = 0
    errors = []

    for record in records:
        try:
            student_id = record['student_id']
            schedule_id = record['schedule_id']
            date = record['date']
            status = record['status']
            time_in = record.get('time_in') or None
            time_out = record.get('time_out') or None
            remarks = record.get('remarks') or None

            # Check if record already exists
            cursor.execute('''
                SELECT id FROM attendance
                WHERE student_id = ? AND schedule_id = ? AND date = ?
            ''', (student_id, schedule_id, date))

            existing = cursor.fetchone()

            if existing:
                # Update existing record
                cursor.execute('''
                    UPDATE attendance
                    SET status = ?, time_in = ?, time_out = ?, remarks = ?
                    WHERE student_id = ? AND schedule_id = ? AND date = ?
                ''', (status, time_in, time_out, remarks, student_id, schedule_id, date))
            else:
                # Insert new record
                cursor.execute('''
                    INSERT INTO attendance (student_id, schedule_id, date, status, time_in, time_out, remarks)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                ''', (student_id, schedule_id, date, status, time_in, time_out, remarks))

            success_count += 1

        except Exception as e:
            errors.append(f"Error for student {record.get('student_id')}: {str(e)}")

    conn.commit()
    conn.close()

    log_activity(session['user_id'], 'batch_attendance_marked',
                f"Batch marked attendance for {success_count} students")

    return jsonify({
        'success': True,
        'message': f'Attendance marked for {success_count} students',
        'success_count': success_count,
        'errors': errors
    })

@app.route('/api/attendance/records', methods=['GET'])
@login_required
def get_attendance_records():
    """Get attendance records with filters"""
    schedule_id = request.args.get('schedule_id')
    student_id = request.args.get('student_id')
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')
    status = request.args.get('status')
    
    conn = get_db()
    cursor = conn.cursor()
    
    query = '''
        SELECT a.*,
               s.student_number,
               u.first_name || ' ' || u.last_name as student_name,
               sub.subject_code, sub.subject_name,
               sec.section_name
        FROM attendance a
        JOIN students s ON a.student_id = s.id
        JOIN users u ON s.user_id = u.id
        JOIN schedules sch ON a.schedule_id = sch.id
        JOIN subjects sub ON sch.subject_id = sub.id
        JOIN sections sec ON sch.section_id = sec.id
        WHERE 1=1
    '''
    params = []
    
    if schedule_id:
        query += ' AND a.schedule_id = ?'
        params.append(schedule_id)
    
    if student_id:
        query += ' AND a.student_id = ?'
        params.append(student_id)
    
    if date_from:
        query += ' AND a.date >= ?'
        params.append(date_from)
    
    if date_to:
        query += ' AND a.date <= ?'
        params.append(date_to)
    
    if status:
        query += ' AND a.status = ?'
        params.append(status)
    
    query += ' ORDER BY a.date DESC, a.time_in DESC'
    
    cursor.execute(query, params)
    records = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'records': records})

@app.route('/api/attendance/recent', methods=['GET'])
@login_required
def get_recent_attendance():
    """Get today's attendance records for live attendance display"""
    today = datetime.now().date()
    schedule_id = request.args.get('schedule_id')

    conn = get_db()
    cursor = conn.cursor()

    query = '''
        SELECT a.*,
               s.student_number as student_code,
               u.first_name || ' ' || u.last_name as full_name,
               s.id as student_id
        FROM attendance a
        JOIN students s ON a.student_id = s.id
        JOIN users u ON s.user_id = u.id
        WHERE a.date = ?
    '''
    params = [today.isoformat()]

    if schedule_id:
        query += ' AND a.schedule_id = ?'
        params.append(schedule_id)

    query += ' ORDER BY a.time_in DESC'

    cursor.execute(query, params)

    records = []
    for row in cursor.fetchall():
        record = dict(row)
        # Calculate total hours
        if record['time_in'] and record['time_out']:
            try:
                time_in = datetime.strptime(record['time_in'], '%H:%M:%S').time()
                time_out = datetime.strptime(record['time_out'], '%H:%M:%S').time()
                duration = datetime.combine(today, time_out) - datetime.combine(today, time_in)
                hours = duration.total_seconds() / 3600
                record['total_hours'] = f"{hours:.2f}"
            except:
                record['total_hours'] = '-'
        else:
            record['total_hours'] = '-'
        records.append(record)

    conn.close()

    return jsonify({'success': True, 'records': records})

@app.route('/api/attendance/students/<int:schedule_id>', methods=['GET'])
@login_required
@role_required('faculty')
def get_students_for_attendance(schedule_id):
    """Get students enrolled in a schedule for attendance taking"""
    date = request.args.get('date')

    conn = get_db()
    cursor = conn.cursor()

    # Verify faculty owns this schedule
    cursor.execute('SELECT id FROM schedules WHERE id = ? AND faculty_id = (SELECT id FROM faculty WHERE user_id = ?)',
                   (schedule_id, session['user_id']))
    if not cursor.fetchone():
        conn.close()
        return jsonify({'success': False, 'message': 'Unauthorized access to schedule'}), 403

    # Get schedule info
    cursor.execute('''
        SELECT sch.*, s.subject_name, sec.section_name, c.course_name
        FROM schedules sch
        JOIN subjects s ON sch.subject_id = s.id
        JOIN sections sec ON sch.section_id = sec.id
        JOIN courses c ON sec.course_id = c.id
        WHERE sch.id = ?
    ''', (schedule_id,))
    schedule = cursor.fetchone()

    if not schedule:
        conn.close()
        return jsonify({'success': False, 'message': 'Schedule not found'}), 404

    # Get enrolled students
    cursor.execute('''
        SELECT s.id, s.student_number,
               u.first_name, u.middle_name, u.last_name,
               ss.enrollment_status
        FROM students s
        JOIN users u ON s.user_id = u.id
        JOIN student_subjects ss ON s.id = ss.student_id
        WHERE ss.schedule_id = ? AND ss.enrollment_status = 'approved'
        ORDER BY u.last_name, u.first_name
    ''', (schedule_id,))

    students = [dict(row) for row in cursor.fetchall()]

    # Get existing attendance records for the date
    attendance_records = []
    if date:
        cursor.execute('''
            SELECT student_id, status, time_in, time_out, remarks
            FROM attendance
            WHERE schedule_id = ? AND date = ?
        ''', (schedule_id, date))
        attendance_records = [dict(row) for row in cursor.fetchall()]

    conn.close()

    return jsonify({
        'success': True,
        'schedule': dict(schedule),
        'students': students,
        'attendance_records': attendance_records
    })

@app.route('/api/attendance/student/recent', methods=['GET'])
@login_required
@role_required('student')
def get_student_recent_attendance():
    """Get student's recent attendance (for student dashboard)"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id FROM students WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()
    
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Student record not found'}), 404
    
    student_id = result['id']
    
    cursor.execute('''
        SELECT a.*,
               sub.subject_code, sub.subject_name,
               sec.section_name
        FROM attendance a
        JOIN schedules sch ON a.schedule_id = sch.id
        JOIN subjects sub ON sch.subject_id = sub.id
        JOIN sections sec ON sch.section_id = sec.id
        WHERE a.student_id = ?
        ORDER BY a.date DESC, a.time_in DESC
        LIMIT 10
    ''', (student_id,))
    records = [dict(row) for row in cursor.fetchall()]
    conn.close()
    
    return jsonify({'success': True, 'records': records})

@app.route('/api/student/my-attendance', methods=['GET'])
@login_required
@role_required('student')
def get_student_full_attendance():
    """Get student's full attendance history with filters"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id FROM students WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()

    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Student record not found'}), 404

    student_id = result['id']

    start_date = request.args.get('start_date')
    end_date = request.args.get('end_date')
    schedule_id = request.args.get('schedule_id')

    query = '''
        SELECT a.*,
               sub.subject_code, sub.subject_name,
               sch.day_of_week, sch.start_time, sch.end_time,
               sec.section_name
        FROM attendance a
        JOIN schedules sch ON a.schedule_id = sch.id
        JOIN subjects sub ON sch.subject_id = sub.id
        JOIN sections sec ON sch.section_id = sec.id
        WHERE a.student_id = ?
    '''
    params = [student_id]

    if start_date:
        query += ' AND a.date >= ?'
        params.append(start_date)
    if end_date:
        query += ' AND a.date <= ?'
        params.append(end_date)
    if schedule_id:
        query += ' AND a.schedule_id = ?'
        params.append(schedule_id)

    query += ' ORDER BY a.date DESC, a.time_in DESC'

    cursor.execute(query, params)
    records = [dict(row) for row in cursor.fetchall()]
    conn.close()

    return jsonify({'success': True, 'attendance': records})

@app.route('/api/student/available-subjects', methods=['GET'])
@login_required
@role_required('student')
def get_available_subjects():
    """Get subjects available for enrollment"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('SELECT id, course_id, year_level FROM students WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()

    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Student record not found'}), 404

    student_id = result['id']
    course_id = result['course_id']
    year_level = result['year_level']

    course_filter = request.args.get('course_id')
    year_filter = request.args.get('year_level')

    if course_filter and course_filter != '':
        course_id = course_filter
    else:
        course_id = None
    if year_filter and year_filter != '':
        year_level = year_filter
    else:
        year_level = None

    # Get available subjects with their schedules
    cursor.execute('''
        SELECT sub.id as subject_id, sub.subject_code, sub.subject_name, sub.units,
               COALESCE(sched.schedule_ids, '') as schedule_ids,
               COALESCE(sched.schedules, '') as schedules,
               COALESCE(sched.sections, '') as sections,
               COALESCE(sched.rooms, '') as rooms,
               COALESCE(sched.faculty_names, '') as faculty_names,
               COALESCE(sched.enrolled_counts, '') as enrolled_counts,
               50 as max_students
        FROM subjects sub
        LEFT JOIN (
            SELECT sch.subject_id,
                   GROUP_CONCAT(sch.id) as schedule_ids,
                   GROUP_CONCAT(sch.day_of_week || ' ' || sch.start_time || '-' || sch.end_time) as schedules,
                   GROUP_CONCAT(sec.section_name) as sections,
                   GROUP_CONCAT(sch.room_code) as rooms,
                   GROUP_CONCAT(u.first_name || ' ' || u.last_name) as faculty_names,
                   GROUP_CONCAT((SELECT COUNT(*) FROM student_subjects WHERE schedule_id = sch.id AND enrollment_status IN ('approved', 'enrolled'))) as enrolled_counts
            FROM schedules sch
            JOIN sections sec ON sch.section_id = sec.id
            JOIN courses c ON sec.course_id = c.id
            JOIN faculty f ON sch.faculty_id = f.id
            JOIN users u ON f.user_id = u.id
            GROUP BY sch.subject_id
        ) sched ON sub.id = sched.subject_id
        WHERE NOT EXISTS (
            SELECT 1 FROM student_subjects ss
            WHERE ss.student_id = ? AND ss.schedule_id IN (
                SELECT sch2.id FROM schedules sch2 WHERE sch2.subject_id = sub.id
            ) AND ss.enrollment_status IN ('approved', 'enrolled', 'pending')
        )
        ORDER BY sub.subject_code
    ''', (student_id,))

    subjects = []
    for row in cursor.fetchall():
        subject = dict(row)
        # Split the grouped values
        subject['schedule_ids'] = subject['schedule_ids'].split(',') if subject['schedule_ids'] else []
        subject['schedules'] = subject['schedules'].split(',') if subject['schedules'] else []
        subject['sections'] = subject['sections'].split(',') if subject['sections'] else []
        subject['rooms'] = subject['rooms'].split(',') if subject['rooms'] else []
        subject['faculty_names'] = subject['faculty_names'].split(',') if subject['faculty_names'] else []
        subject['enrolled_counts'] = [int(x) for x in subject['enrolled_counts'].split(',')] if subject['enrolled_counts'] else []
        subjects.append(subject)
    conn.close()

    return jsonify({'success': True, 'subjects': subjects})

# ============================================================================
# ANNOUNCEMENT ROUTES
# ============================================================================

@app.route('/api/announcements', methods=['GET'])
@login_required
def get_announcements():
    """Get announcements"""
    status = request.args.get('status', 'published')
    limit = request.args.get('limit')

    conn = get_db()
    cursor = conn.cursor()

    query = '''
        SELECT a.*, u.first_name || ' ' || u.last_name as created_by_name
        FROM announcements a
        JOIN users u ON a.created_by = u.id
    '''
    params = []

    if session['user_type'] in ['super_admin', 'secretary']:
        # Admin can see all
        query += ' WHERE a.status = ?'
        params.append(status)
    else:
        # Others see only published
        query += " WHERE a.status = 'published'"

    query += ' ORDER BY a.created_at DESC'

    if limit:
        query += ' LIMIT ?'
        params.append(int(limit))

    cursor.execute(query, params)

    announcements = [dict(row) for row in cursor.fetchall()]
    conn.close()

    return jsonify({'success': True, 'announcements': announcements})

@app.route('/api/announcements', methods=['POST'])
@login_required
@role_required('super_admin', 'secretary')
def create_announcement():
    """Create announcement"""
    data = request.json
    title = data.get('title')
    content = data.get('content')
    status = data.get('status', 'draft')
    
    if not title or not content:
        return jsonify({'success': False, 'message': 'Title and content required'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    published_at = datetime.now() if status == 'published' else None
    
    cursor.execute('''
        INSERT INTO announcements (title, content, status, created_by, published_at)
        VALUES (?, ?, ?, ?, ?)
    ''', (title, content, status, session['user_id'], published_at))
    
    announcement_id = cursor.lastrowid
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'announcement_created', f"Created announcement: {title}")
    
    return jsonify({
        'success': True,
        'message': 'Announcement created successfully',
        'announcement_id': announcement_id
    })

@app.route('/api/announcements/<int:announcement_id>', methods=['PUT'])
@login_required
@role_required('super_admin', 'secretary')
def update_announcement(announcement_id):
    """Update announcement"""
    data = request.json
    
    conn = get_db()
    cursor = conn.cursor()
    
    published_at = None
    if data.get('status') == 'published':
        cursor.execute('SELECT published_at FROM announcements WHERE id = ?', (announcement_id,))
        result = cursor.fetchone()
        published_at = result['published_at'] or datetime.now()
    
    cursor.execute('''
        UPDATE announcements 
        SET title = ?, content = ?, status = ?, published_at = ?
        WHERE id = ?
    ''', (data.get('title'), data.get('content'), data.get('status'), published_at, announcement_id))
    
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'announcement_updated', f"Updated announcement ID: {announcement_id}")
    
    return jsonify({'success': True, 'message': 'Announcement updated successfully'})

@app.route('/api/announcements/<int:announcement_id>', methods=['DELETE'])
@login_required
@role_required('super_admin', 'secretary')
def delete_announcement(announcement_id):
    """Delete announcement"""
    conn = get_db()
    cursor = conn.cursor()
    cursor.execute('DELETE FROM announcements WHERE id = ?', (announcement_id,))
    conn.commit()
    conn.close()
    
    log_activity(session['user_id'], 'announcement_deleted', f"Deleted announcement ID: {announcement_id}")
    
    return jsonify({'success': True, 'message': 'Announcement deleted successfully'})

# ============================================================================
# DASHBOARD & STATISTICS ROUTES
# ============================================================================

@app.route('/api/dashboard/admin', methods=['GET'])
@login_required
@role_required('super_admin', 'secretary')
def admin_dashboard():
    """Get admin dashboard statistics"""
    conn = get_db()
    cursor = conn.cursor()

    official_statuses = ('approved', 'enrolled')

    # Treat CITCS as programs related to computing and information technology.
    citcs_filter = '''
        (
            UPPER(c.course_code) IN ('BSCS', 'BSIT', 'BSIS', 'BSCPE', 'ACT')
            OR UPPER(c.course_name) IN ('BSCS', 'BSIT', 'BSIS', 'BSCPE', 'ACT')
            OR UPPER(c.course_code) LIKE '%BSCS%'
            OR UPPER(c.course_code) LIKE '%BSIT%'
            OR UPPER(c.course_code) LIKE '%BSIS%'
            OR UPPER(c.course_code) LIKE '%BSCPE%'
            OR UPPER(c.course_code) LIKE 'ITE%'
            OR UPPER(c.course_name) LIKE '%COMPUTER%'
            OR UPPER(c.course_name) LIKE '%INFORMATION TECHNOLOGY%'
            OR UPPER(c.course_name) LIKE '%INFORMATION SYSTEM%'
            OR UPPER(c.course_name) LIKE '%BSCS%'
            OR UPPER(c.course_name) LIKE '%BSIT%'
            OR UPPER(c.course_name) LIKE '%BSIS%'
            OR UPPER(c.course_name) LIKE '%BSCPE%'
        )
    '''
    
    # Total counts
    cursor.execute('SELECT COUNT(*) as count FROM students WHERE enrollment_status = "approved"')
    total_students = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM students WHERE enrollment_status = "pending"')
    pending_students = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM faculty')
    total_faculty = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM courses')
    total_courses = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM subjects')
    total_subjects = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM schedules')
    total_schedules = cursor.fetchone()['count']

    # CITCS officially enrolled analytics
    cursor.execute(f'''
        SELECT COUNT(*) as count
        FROM students s
        JOIN courses c ON s.course_id = c.id
        WHERE s.enrollment_status IN (?, ?)
          AND {citcs_filter}
    ''', official_statuses)
    citcs_officially_enrolled = cursor.fetchone()['count']

    cursor.execute(f'''
        SELECT COUNT(*) as count
        FROM students s
        JOIN courses c ON s.course_id = c.id
        WHERE s.enrollment_status = 'pending'
          AND {citcs_filter}
    ''')
    citcs_pending = cursor.fetchone()['count']

    cursor.execute(f'''
        SELECT
            c.course_code,
            c.course_name,
            COUNT(*) as enrolled_count
        FROM students s
        JOIN courses c ON s.course_id = c.id
        WHERE s.enrollment_status IN (?, ?)
          AND {citcs_filter}
        GROUP BY c.id, c.course_code, c.course_name
        ORDER BY enrolled_count DESC, c.course_name ASC
    ''', official_statuses)
    citcs_by_program = [dict(row) for row in cursor.fetchall()]

    cursor.execute(f'''
        SELECT
            s.year_level,
            COUNT(*) as enrolled_count
        FROM students s
        JOIN courses c ON s.course_id = c.id
        WHERE s.enrollment_status IN (?, ?)
          AND {citcs_filter}
        GROUP BY s.year_level
        ORDER BY s.year_level ASC
    ''', official_statuses)
    citcs_by_year = [dict(row) for row in cursor.fetchall()]
    
    # Today's attendance
    today = datetime.now().date()
    cursor.execute('SELECT COUNT(DISTINCT student_id) as count FROM attendance WHERE date = ?', (today,))
    today_attendance = cursor.fetchone()['count']
    
    # Recent activity
    cursor.execute('''
        SELECT * FROM activity_logs 
        ORDER BY created_at DESC 
        LIMIT 10
    ''')
    recent_activity = [dict(row) for row in cursor.fetchall()]
    
    conn.close()
    
    return jsonify({
        'success': True,
        'stats': {
            'total_students': total_students,
            'pending_students': pending_students,
            'total_faculty': total_faculty,
            'total_courses': total_courses,
            'total_subjects': total_subjects,
            'total_schedules': total_schedules,
            'today_attendance': today_attendance
        },
        'citcs_analytics': {
            'officially_enrolled': citcs_officially_enrolled,
            'pending': citcs_pending,
            'by_program': citcs_by_program,
            'by_year': citcs_by_year
        },
        'recent_activity': recent_activity
    })

@app.route('/api/dashboard/faculty', methods=['GET'])
@login_required
@role_required('faculty')
def faculty_dashboard():
    """Get faculty dashboard statistics"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get faculty_id
    cursor.execute('SELECT id FROM faculty WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()
    
    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Faculty record not found'}), 404
    
    faculty_id = result['id']
    
    # Assigned subjects count
    cursor.execute('''
        SELECT COUNT(*) as count FROM faculty_subjects fs
        JOIN subjects s ON fs.subject_id = s.id
        WHERE fs.faculty_id = ?
    ''', (faculty_id,))
    assigned_subjects = cursor.fetchone()['count']
    
    # Active schedules
    cursor.execute('''
        SELECT COUNT(*) as count FROM schedules WHERE faculty_id = ?
    ''', (faculty_id,))
    active_schedules = cursor.fetchone()['count']
    
    # Total students in classes
    cursor.execute('''
        SELECT COUNT(DISTINCT ss.student_id) as count
        FROM student_subjects ss
        JOIN schedules sch ON ss.schedule_id = sch.id
        WHERE sch.faculty_id = ? AND ss.enrollment_status = 'approved'
    ''', (faculty_id,))
    total_students = cursor.fetchone()['count']
    
    # Today's attendance count
    today = datetime.now().date()
    cursor.execute('''
        SELECT COUNT(*) as count
        FROM attendance a
        JOIN schedules sch ON a.schedule_id = sch.id
        WHERE sch.faculty_id = ? AND a.date = ?
    ''', (faculty_id, today))
    today_attendance = cursor.fetchone()['count']
    
    conn.close()
    
    return jsonify({
        'success': True,
        'stats': {
            'assigned_subjects': assigned_subjects,
            'active_schedules': active_schedules,
            'total_students': total_students,
            'today_attendance': today_attendance
        }
    })

@app.route('/api/dashboard/secretary', methods=['GET'])
@login_required
@role_required('secretary')
def secretary_dashboard():
    """Get secretary dashboard statistics"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Total counts
    cursor.execute('SELECT COUNT(*) as count FROM students WHERE enrollment_status = "approved"')
    total_students = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM students WHERE enrollment_status = "pending"')
    pending_students = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM faculty')
    total_faculty = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM courses')
    total_courses = cursor.fetchone()['count']
    
    cursor.execute('SELECT COUNT(*) as count FROM student_subjects WHERE enrollment_status = "pending"')
    pending_enrollments = cursor.fetchone()['count']
    
    # Today's attendance
    today = datetime.now().date()
    cursor.execute('SELECT COUNT(DISTINCT student_id) as count FROM attendance WHERE date = ?', (today,))
    today_attendance = cursor.fetchone()['count']
    
    # Recent activity
    cursor.execute('''
        SELECT al.*, 
               u.first_name || ' ' || u.last_name as user_name
        FROM activity_logs al
        JOIN users u ON al.user_id = u.id
        ORDER BY created_at DESC 
        LIMIT 10
    ''')
    recent_activity = [dict(row) for row in cursor.fetchall()]
    
    conn.close()
    
    return jsonify({
        'success': True,
        'stats': {
            'total_students': total_students,
            'pending_students': pending_students,
            'pending_enrollments': pending_enrollments,
            'total_faculty': total_faculty,
            'total_courses': total_courses,
            'today_attendance': today_attendance
        },
        'recent_activity': recent_activity
    })

@app.route('/api/dashboard/student', methods=['GET'])
@login_required
@role_required('student')
def student_dashboard():
    """Get student dashboard statistics"""
    conn = get_db()
    cursor = conn.cursor()
    
    # Get student info
    cursor.execute('''
        SELECT s.*, 
               u.first_name, u.middle_name, u.last_name,
               c.course_name, c.course_code,
               sec.section_name
        FROM students s
        JOIN users u ON s.user_id = u.id
        JOIN courses c ON s.course_id = c.id
        LEFT JOIN sections sec ON s.section_id = sec.id
        WHERE s.user_id = ?
    ''', (session['user_id'],))
    
    student = cursor.fetchone()
    
    if not student:
        conn.close()
        return jsonify({'success': False, 'message': 'Student record not found'}), 404
    
    student_id = student['id']
    
    # Enrolled subjects count
    cursor.execute('''
        SELECT COUNT(*) as count FROM student_subjects 
        WHERE student_id = ? AND enrollment_status = 'approved'
    ''', (student_id,))
    enrolled_subjects = cursor.fetchone()['count']
    
    # Pending enrollments
    cursor.execute('''
        SELECT COUNT(*) as count FROM student_subjects 
        WHERE student_id = ? AND enrollment_status = 'pending'
    ''', (student_id,))
    pending_enrollments = cursor.fetchone()['count']
    
    # Attendance rate (last 30 days)
    date_30_days_ago = (datetime.now() - timedelta(days=30)).date()
    cursor.execute('''
        SELECT 
            COUNT(*) as total,
            SUM(CASE WHEN status = 'present' THEN 1 ELSE 0 END) as present
        FROM attendance
        WHERE student_id = ? AND date >= ?
    ''', (student_id, date_30_days_ago))
    
    attendance_data = cursor.fetchone()
    attendance_rate = 0
    if attendance_data['total'] > 0:
        attendance_rate = round((attendance_data['present'] / attendance_data['total']) * 100, 2)
    
    conn.close()
    
    return jsonify({
        'success': True,
        'student_info': dict(student),
        'stats': {
            'enrolled_subjects': enrolled_subjects,
            'pending_enrollments': pending_enrollments,
            'attendance_rate': attendance_rate,
            'total_attendance_days': attendance_data['total']
        }
    })

# ============================================================================
# REPORTS & EXPORT ROUTES
# ============================================================================

@app.route('/api/reports/attendance/export', methods=['GET'])
@login_required
@role_required('super_admin', 'secretary', 'faculty')
def export_attendance_report():
    """Export attendance report as CSV"""
    schedule_id = request.args.get('schedule_id')
    date_from = request.args.get('date_from')
    date_to = request.args.get('date_to')
    
    conn = get_db()
    cursor = conn.cursor()
    
    query = '''
        SELECT 
            s.student_number,
            u.first_name || ' ' || u.last_name as student_name,
            sub.subject_code,
            sub.subject_name,
            sec.section_name,
            a.date,
            a.time_in,
            a.time_out,
            a.status,
            a.remarks
        FROM attendance a
        JOIN students s ON a.student_id = s.id
        JOIN users u ON s.user_id = u.id
        JOIN schedules sch ON a.schedule_id = sch.id
        JOIN subjects sub ON sch.subject_id = sub.id
        JOIN sections sec ON sch.section_id = sec.id
        WHERE 1=1
    '''
    params = []
    
    if schedule_id:
        query += ' AND a.schedule_id = ?'
        params.append(schedule_id)
    
    if date_from:
        query += ' AND a.date >= ?'
        params.append(date_from)
    
    if date_to:
        query += ' AND a.date <= ?'
        params.append(date_to)
    
    query += ' ORDER BY a.date DESC, s.student_number'
    
    cursor.execute(query, params)
    records = cursor.fetchall()
    conn.close()
    
    # Generate CSV
    output = io.StringIO()
    writer = csv.writer(output)
    
    # Header
    writer.writerow(['Student Number', 'Student Name', 'Subject Code', 'Subject Name', 
                    'Section', 'Date', 'Time In', 'Time Out', 'Status', 'Remarks'])
    
    # Data
    for record in records:
        writer.writerow([
            record['student_number'],
            record['student_name'],
            record['subject_code'],
            record['subject_name'],
            record['section_name'],
            record['date'],
            record['time_in'] or '',
            record['time_out'] or '',
            record['status'],
            record['remarks'] or ''
        ])
    
    # Prepare response
    output.seek(0)
    
    from flask import make_response
    response = make_response(output.getvalue())
    response.headers['Content-Type'] = 'text/csv'
    response.headers['Content-Disposition'] = f'attachment; filename=attendance_report_{datetime.now().strftime("%Y%m%d")}.csv'
    
    log_activity(session['user_id'], 'report_exported', 'Exported attendance report')
    
    return response

@app.route('/api/faculty/reports/attendance', methods=['GET'])
@login_required
@role_required('faculty')
def get_faculty_attendance_report():
    """Get attendance report for faculty's subjects"""
    subject_id = request.args.get('subject_id')
    month = request.args.get('month')
    year = request.args.get('year')
    export = request.args.get('export')

    conn = get_db()
    cursor = conn.cursor()

    # Get faculty_id
    cursor.execute('SELECT id FROM faculty WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()

    if not result:
        conn.close()
        return jsonify({'success': False, 'message': 'Faculty record not found'}), 404

    faculty_id = result['id']

    # Build query for attendance summary
    query = '''
        SELECT
            sub.id as subject_id, sub.subject_code, sub.subject_name,
            sec.section_name,
            COUNT(DISTINCT ss.student_id) as total_students,
            COUNT(DISTINCT CASE WHEN a.status = 'present' THEN a.student_id END) as present_count,
            COUNT(DISTINCT CASE WHEN a.status = 'late' THEN a.student_id END) as late_count,
            COUNT(DISTINCT CASE WHEN a.status = 'absent' THEN a.student_id END) as absent_count,
            ROUND(
                (COUNT(DISTINCT CASE WHEN a.status IN ('present', 'late') THEN a.student_id END) * 100.0) /
                NULLIF(COUNT(DISTINCT ss.student_id), 0), 1
            ) as attendance_rate
        FROM schedules sch
        JOIN subjects sub ON sch.subject_id = sub.id
        JOIN sections sec ON sch.section_id = sec.id
        LEFT JOIN student_subjects ss ON sch.id = ss.schedule_id AND ss.enrollment_status = 'approved'
        LEFT JOIN attendance a ON sch.id = a.schedule_id
        WHERE sch.faculty_id = ?
    '''
    params = [faculty_id]

    if subject_id:
        query += ' AND sub.id = ?'
        params.append(subject_id)

    if month and year:
        query += ' AND strftime("%m", a.date) = ? AND strftime("%Y", a.date) = ?'
        params.extend([month, year])
    elif year:
        query += ' AND strftime("%Y", a.date) = ?'
        params.append(year)

    query += '''
        GROUP BY sub.id, sec.id
        ORDER BY sub.subject_code, sec.section_name
    '''

    cursor.execute(query, params)
    report_data = [dict(row) for row in cursor.fetchall()]

    # Calculate summary from detailed records
    summary_query = '''
        SELECT
            COUNT(DISTINCT a.date) as total_classes,
            COUNT(DISTINCT CASE WHEN a.status IN ('present', 'late') THEN a.id END) as total_present,
            COUNT(DISTINCT CASE WHEN a.status = 'absent' THEN a.id END) as total_absent,
            ROUND(
                (COUNT(DISTINCT CASE WHEN a.status IN ('present', 'late') THEN a.id END) * 100.0) /
                NULLIF(COUNT(DISTINCT a.id), 0), 1
            ) as average_attendance
        FROM schedules sch
        JOIN attendance a ON sch.id = a.schedule_id
        WHERE sch.faculty_id = ?
    '''
    summary_params = [faculty_id]

    if subject_id:
        summary_query += ' AND sch.subject_id = ?'
        summary_params.append(subject_id)

    if month and year:
        summary_query += ' AND strftime("%m", a.date) = ? AND strftime("%Y", a.date) = ?'
        summary_params.extend([month, year])
    elif year:
        summary_query += ' AND strftime("%Y", a.date) = ?'
        summary_params.append(year)

    cursor.execute(summary_query, summary_params)
    summary_row = cursor.fetchone()
    summary = dict(summary_row) if summary_row else {
        'total_classes': 0,
        'average_attendance': 0,
        'total_present': 0,
        'total_absent': 0
    }

    if export == 'csv':
        # Generate detailed CSV with all attendance records
        output = io.StringIO()
        writer = csv.writer(output)

        # Write header
        writer.writerow(['Subject', 'Section', 'Date', 'Student Name', 'Student Number', 'Time In', 'Time Out', 'Status'])

        # Query detailed attendance records
        detail_query = '''
            SELECT
                sub.subject_name, sub.subject_code,
                sec.section_name,
                a.date,
                u.first_name || ' ' || u.last_name as student_name,
                st.student_number,
                a.time_in,
                a.time_out,
                a.status
            FROM schedules sch
            JOIN subjects sub ON sch.subject_id = sub.id
            JOIN sections sec ON sch.section_id = sec.id
            JOIN attendance a ON sch.id = a.schedule_id
            JOIN students st ON a.student_id = st.id
            JOIN users u ON st.user_id = u.id
            WHERE sch.faculty_id = ?
        '''
        detail_params = [faculty_id]

        if subject_id:
            detail_query += ' AND sub.id = ?'
            detail_params.append(subject_id)

        if month and year:
            detail_query += ' AND strftime("%m", a.date) = ? AND strftime("%Y", a.date) = ?'
            detail_params.extend([month, year])
        elif year:
            detail_query += ' AND strftime("%Y", a.date) = ?'
            detail_params.append(year)

        detail_query += ' ORDER BY a.date DESC, sub.subject_code, sec.section_name, u.last_name'

        cursor.execute(detail_query, detail_params)
        detail_data = [dict(row) for row in cursor.fetchall()]

        # Write data
        for row in detail_data:
            writer.writerow([
                f"{row['subject_name']} ({row['subject_code']})",
                row['section_name'],
                row['date'],
                row['student_name'],
                row['student_number'],
                row['time_in'] or '',
                row['time_out'] or '',
                row['status']
            ])

        output.seek(0)
        filename = f"attendance_report_{datetime.now().strftime('%Y%m%d_%H%M%S')}.csv"
        conn.close()
        return Response(
            output.getvalue(),
            mimetype='text/csv',
            headers={'Content-Disposition': f'attachment; filename={filename}'}
        )

    conn.close()
    return jsonify({
        'success': True,
        'summary': summary,
        'report': report_data
    })

@app.route('/api/reports/students/export', methods=['GET'])
@login_required
@role_required('super_admin', 'secretary')
def export_students_report():
    """Export students report as CSV"""
    conn = get_db()
    cursor = conn.cursor()
    
    cursor.execute('''
        SELECT 
            s.student_number,
            u.first_name,
            u.middle_name,
            u.last_name,
            u.email,
            u.phone,
            c.course_code,
            c.course_name,
            s.year_level,
            sec.section_name,
            s.enrollment_status,
            CASE WHEN s.fingerprint_enrolled = 1 THEN 'Yes' ELSE 'No' END as fingerprint_enrolled
        FROM students s
        JOIN users u ON s.user_id = u.id
        JOIN courses c ON s.course_id = c.id
        LEFT JOIN sections sec ON s.section_id = sec.id
        ORDER BY c.course_name, s.year_level, u.last_name, u.first_name
    ''')
    
    students = cursor.fetchall()
    conn.close()
    
    # Generate CSV
    output = io.StringIO()
    writer = csv.writer(output)
    
    # Header
    writer.writerow(['Student Number', 'First Name', 'Middle Name', 'Last Name', 'Email', 
                    'Phone', 'Course Code', 'Course Name', 'Year Level', 'Section', 
                    'Enrollment Status', 'Fingerprint Enrolled'])
    
    # Data
    for student in students:
        writer.writerow([
            student['student_number'],
            student['first_name'],
            student['middle_name'] or '',
            student['last_name'],
            student['email'],
            student['phone'] or '',
            student['course_code'],
            student['course_name'],
            student['year_level'],
            student['section_name'] or '',
            student['enrollment_status'],
            student['fingerprint_enrolled']
        ])
    
    output.seek(0)
    
    from flask import make_response
    response = make_response(output.getvalue())
    response.headers['Content-Type'] = 'text/csv'
    response.headers['Content-Disposition'] = f'attachment; filename=students_report_{datetime.now().strftime("%Y%m%d")}.csv'
    
    log_activity(session['user_id'], 'report_exported', 'Exported students report')
    
    return response

# ============================================================================
# STUDENT REGISTRATION (PUBLIC)
# ============================================================================

@app.route('/api/register', methods=['POST'])
def student_register():
    """Public student registration (pending approval)"""
    data = request.json
    
    # Validate required fields
    required = ['email', 'password', 'confirm_password', 'first_name', 'last_name', 
                'student_number', 'course_id', 'year_level']
    
    for field in required:
        if not data.get(field):
            return jsonify({'success': False, 'message': f'{field} is required'}), 400
    
    if data['password'] != data['confirm_password']:
        return jsonify({'success': False, 'message': 'Passwords do not match'}), 400
    
    if len(data['password']) < 6:
        return jsonify({'success': False, 'message': 'Password must be at least 6 characters'}), 400
    
    conn = get_db()
    cursor = conn.cursor()
    
    try:
        # Create user account
        password_hash = hash_password(data['password'])
        cursor.execute('''
            INSERT INTO users (email, password_hash, user_type, first_name, middle_name, last_name, phone)
            VALUES (?, ?, 'student', ?, ?, ?, ?)
        ''', (data['email'], password_hash, data['first_name'], data.get('middle_name'), 
              data['last_name'], data.get('phone')))
        
        user_id = cursor.lastrowid
        
        # Create student record (pending status)
        cursor.execute('''
            INSERT INTO students (user_id, student_number, course_id, year_level, enrollment_status)
            VALUES (?, ?, ?, ?, 'pending')
        ''', (user_id, data['student_number'], data['course_id'], data['year_level']))
        
        conn.commit()
        conn.close()
        
        return jsonify({
            'success': True,
            'message': 'Registration successful! Please wait for admin approval.'
        })
    except sqlite3.IntegrityError as e:
        conn.close()
        if 'email' in str(e):
            return jsonify({'success': False, 'message': 'Email already registered'}), 400
        elif 'student_number' in str(e):
            return jsonify({'success': False, 'message': 'Student number already exists'}), 400
        return jsonify({'success': False, 'message': 'Registration failed'}), 400

# ============================================================================
# WEB ROUTES (Templates)
# ============================================================================

@app.route('/')
def home():
    """Home page - redirect to login"""
    return redirect(url_for('login_page'))

@app.route('/signin')
def login_page():
    """Login page"""
    return render_template('login.html')

@app.route('/register')
def register():
    """Student registration page"""
    return render_template('register.html')

@app.route('/dashboard/admin')
@login_required
@role_required('super_admin', 'secretary')
def dashboard_admin():
    """Admin dashboard"""
    return render_template('dashboard_admin.html')

@app.route('/dashboard/faculty')
@login_required
@role_required('faculty')
def dashboard_faculty():
    """Faculty dashboard"""
    return render_template('dashboard_faculty.html')

@app.route('/dashboard/secretary')
@login_required
@role_required('secretary')
def dashboard_secretary():
    """Secretary dashboard"""
    return render_template('dashboard_secretary.html')

@app.route('/dashboard/student')
@login_required
@role_required('student')
def dashboard_student():
    """Student dashboard"""
    return render_template('dashboard_student.html')

@app.route('/dashboard')
@login_required
def dashboard():
    """Redirect to appropriate dashboard based on user type"""
    user_type = session.get('user_type')
    if user_type == 'super_admin':
        return redirect(url_for('dashboard_admin'))
    elif user_type == 'secretary':
        return redirect(url_for('dashboard_secretary'))
    elif user_type == 'faculty':
        return redirect(url_for('dashboard_faculty'))
    elif user_type == 'student':
        return redirect(url_for('dashboard_student'))
    else:
        return redirect(url_for('login'))

# ============================================================================
# PAGE ROUTES
# ============================================================================

@app.route('/courses')
@login_required
@role_required('super_admin', 'secretary')
def courses():
    """Courses management page"""
    return render_template('courses.html')

@app.route('/sections')
@login_required
@role_required('super_admin', 'secretary')
def sections():
    """Sections management page"""
    return render_template('sections.html')

@app.route('/subjects')
@login_required
@role_required('super_admin')
def subjects():
    """Subjects management page"""
    return render_template('subjects.html')

@app.route('/schedules')
@login_required
@role_required('super_admin')
def schedules():
    """Schedules management page"""
    return render_template('schedules.html')

@app.route('/students')
@login_required
@role_required('super_admin', 'secretary')
def students():
    """Students management page"""
    return render_template('students.html')

@app.route('/secretary')
@login_required
@role_required('super_admin')
def secretary():
    """Secretary management page"""
    return render_template('secretary.html')

@app.route('/faculty')
@login_required
@role_required('super_admin')
def faculty():
    """Faculty management page"""
    return render_template('faculty.html')

@app.route('/pending-students')
@login_required
@role_required('super_admin', 'secretary')
def pending_students():
    """Pending students approval page"""
    return render_template('pending_students.html')

@app.route('/pending-enrollments')
@login_required
@role_required('super_admin', 'secretary')
def pending_enrollments():
    """Pending subject enrollments approval page"""
    return render_template('pending_enrollments.html')

@app.route('/attendance-records')
@login_required
def attendance_records():
    """Attendance records page"""
    return render_template('attendance_records.html')

@app.route('/fingerprint-management')
@login_required
@role_required('super_admin', 'secretary', 'faculty')
def fingerprint_management():
    """Fingerprint management page"""
    return render_template('fingerprint_management.html')

@app.route('/announcements')
@login_required
@role_required('super_admin', 'secretary')
def announcements():
    """Announcements management page"""
    return render_template('announcements.html')

@app.route('/reports')
@login_required
def reports():
    """Reports page"""
    return render_template('reports.html')

@app.route('/settings')
@login_required
def settings():
    """Settings page"""
    user_type = session.get('user_type')
    if user_type == 'student':
        return render_template('settings_student.html')
    elif user_type == 'faculty':
        return render_template('settings_faculty.html')
    else:
        return render_template('settings.html')

# Faculty specific routes
@app.route('/faculty/subjects')
@login_required
@role_required('faculty')
def faculty_subjects():
    """Faculty subjects page"""
    conn = get_db()
    cursor = conn.cursor()

    # Get faculty_id
    cursor.execute('SELECT id FROM faculty WHERE user_id = ?', (session['user_id'],))
    result = cursor.fetchone()

    if not result:
        conn.close()
        return redirect(url_for('login'))

    faculty_id = result['id']

    # Get subjects
    cursor.execute('''
        SELECT s.id, s.subject_code, s.subject_name, s.units, s.description,
               sch.day_of_week, sch.start_time, sch.end_time, sch.room_code,
               sec.section_name, sec.year_level,
               c.course_name, c.course_code,
               COUNT(DISTINCT ss.student_id) as enrolled_students
        FROM faculty_subjects fs
        JOIN subjects s ON fs.subject_id = s.id
        LEFT JOIN schedules sch ON s.id = sch.subject_id AND sch.faculty_id = fs.faculty_id
        LEFT JOIN sections sec ON sch.section_id = sec.id
        LEFT JOIN courses c ON sec.course_id = c.id
        LEFT JOIN student_subjects ss ON sch.id = ss.schedule_id AND ss.enrollment_status = 'approved'
        WHERE fs.faculty_id = ?
        GROUP BY s.id, sch.id
        ORDER BY s.subject_code, sch.day_of_week
    ''', (faculty_id,))

    subjects = [dict(row) for row in cursor.fetchall()]
    conn.close()

    return render_template('faculty_subjects.html', subjects=subjects)

@app.route('/faculty/attendance')
@login_required
@role_required('faculty')
def faculty_attendance():
    """Faculty attendance taking page"""
    return render_template('faculty_attendance.html')

@app.route('/faculty/reports')
@login_required
@role_required('faculty')
def faculty_reports():
    """Faculty reports page"""
    return render_template('faculty_reports.html')

@app.route('/faculty/live-attendance')
@login_required
@role_required('faculty')
def faculty_live_attendance():
    """Live fingerprint attendance page"""
    schedule_id = request.args.get('schedule_id')
    return render_template('live_attendance.html', schedule_id=schedule_id)

@app.route('/api/attendance/recognize', methods=['POST'])
@login_required
def recognize_student():
    """Recognize student fingerprint and mark attendance"""
    global zkfp2, device_connected, students_cache

    if not device_connected:
        return jsonify({'success': False, 'message': 'Device not connected'}), 400

    data = request.json or {}
    action_type = data.get('action_type', 'checkin')
    schedule_id = data.get('schedule_id')

    try:
        zkfp2.Light('green')
        timeout = 10
        start_time = time.time()

        while time.time() - start_time < timeout:
            capture = zkfp2.AcquireFingerprint()
            if capture:
                tmp, img = capture
                student_id, score = zkfp2.DBIdentify(tmp)

                img_base64 = image_to_base64(img)

                if student_id > 0 and student_id in students_cache:
                    # Get student details
                    conn = get_db()
                    cursor = conn.cursor()
                    cursor.execute('SELECT * FROM students s JOIN users u ON s.user_id = u.id WHERE s.id = ?', (student_id,))
                    student_row = cursor.fetchone()
                    conn.close()

                    if student_row:
                        student_name = f"{student_row['first_name']} {student_row['last_name']}"

                        # Check if already checked in/out today for this schedule
                        today = datetime.now().date()
                        conn = get_db()
                        cursor = conn.cursor()
                        cursor.execute('''
                            SELECT * FROM attendance
                            WHERE student_id = ? AND date = ? AND schedule_id = ?
                            ORDER BY created_at DESC LIMIT 1
                        ''', (student_id, today, schedule_id))
                        existing = cursor.fetchone()
                        conn.close()

                        if action_type == 'checkin':
                            if existing and existing['time_in']:
                                zkfp2.Light('red')
                                return jsonify({
                                    'success': True,
                                    'recognized': True,
                                    'student_id': student_id,
                                    'student_name': student_name,
                                    'score': score,
                                    'image': img_base64,
                                    'message': 'Already checked in today'
                                })
                            else:
                                # Mark check in
                                conn = get_db()
                                cursor = conn.cursor()
                                now = datetime.now()
                                cursor.execute('''
                                    INSERT OR REPLACE INTO attendance (student_id, schedule_id, date, time_in, status)
                                    VALUES (?, ?, ?, ?, 'present')
                                ''', (student_id, schedule_id, today, now.time().strftime('%H:%M:%S')))
                                conn.commit()
                                conn.close()
                                zkfp2.Light('green')
                                return jsonify({
                                    'success': True,
                                    'recognized': True,
                                    'student_id': student_id,
                                    'student_name': student_name,
                                    'score': score,
                                    'image': img_base64,
                                    'action': 'checkin',
                                    'time': now.time().strftime('%H:%M:%S')
                                })
                        elif action_type == 'checkout':
                            if not existing or not existing['time_in']:
                                zkfp2.Light('red')
                                return jsonify({
                                    'success': True,
                                    'recognized': True,
                                    'student_id': student_id,
                                    'student_name': student_name,
                                    'score': score,
                                    'image': img_base64,
                                    'message': 'Not checked in yet'
                                })
                            elif existing['time_out']:
                                zkfp2.Light('red')
                                return jsonify({
                                    'success': True,
                                    'recognized': True,
                                    'student_id': student_id,
                                    'student_name': student_name,
                                    'score': score,
                                    'image': img_base64,
                                    'message': 'Already checked out today'
                                })
                            else:
                                # Mark check out
                                conn = get_db()
                                cursor = conn.cursor()
                                now = datetime.now()
                                cursor.execute('''
                                    UPDATE attendance SET time_out = ? WHERE student_id = ? AND date = ? AND schedule_id = ?
                                ''', (now.time().strftime('%H:%M:%S'), student_id, today, schedule_id))
                                conn.commit()
                                conn.close()
                                zkfp2.Light('green')
                                return jsonify({
                                    'success': True,
                                    'recognized': True,
                                    'student_id': student_id,
                                    'student_name': student_name,
                                    'score': score,
                                    'image': img_base64,
                                    'action': 'checkout',
                                    'time': now.time().strftime('%H:%M:%S')
                                })
                else:
                    zkfp2.Light('red')
                    return jsonify({
                        'success': True,
                        'recognized': False,
                        'message': 'Fingerprint not recognized',
                        'image': img_base64
                    })
            time.sleep(0.1)

        zkfp2.Light('red')
        return jsonify({'success': False, 'message': 'Timeout: No fingerprint detected'}), 408
    except Exception as e:
        zkfp2.Light('red')
        return jsonify({'success': False, 'message': str(e)}), 500

# Student specific routes
@app.route('/student/subjects')
@login_required
@role_required('student')
def student_subjects():
    """Student subjects page"""
    return render_template('student_subjects.html')

@app.route('/student/attendance')
@login_required
@role_required('student')
def student_attendance():
    """Student attendance page"""
    return render_template('student_attendance.html')

@app.route('/enroll-subjects')
@login_required
@role_required('student')
def enroll_subjects():
    """Student subject enrollment page"""
    return render_template('enroll_subjects.html')

# ============================================================================
# MAIN APPLICATION
# ============================================================================

@app.route('/api/test', methods=['GET', 'HEAD'])
def api_test():
    """Simple API test endpoint"""
    return jsonify({
        'status': 'success',
        'message': 'API is working'
    })

@app.route('/api/health', methods=['GET'])
def health_check():
    """Health check endpoint"""
    return jsonify({
        'status': 'healthy',
        'timestamp': datetime.now().isoformat(),
        'fingerprint_enabled': FINGERPRINT_ENABLED
    })

if __name__ == '__main__':
    print("\n" + "="*80)
    print("QSU ATTENDANCE SYSTEM - STARTING")
    print("="*80)
    print(f"Database: {DATABASE}")
    print(f"Fingerprint Support: {'Enabled' if FINGERPRINT_ENABLED else 'Disabled'}")
    print("="*80 + "\n")
    
    # Initialize database
    init_db()
    
    print("\n" + "="*80)
    print("SERVER READY")
    print("="*80)
    print("Default Admin Account:")
    print("  Email: admin@qsu.edu.ph")
    print("  Password: admin123")
    print("="*80 + "\n")
    
    # Run Flask app
    app.run(debug=True, host='0.0.0.0', port=5000)