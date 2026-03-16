import os
import json
import io
import csv
import glob
from functools import wraps
from flask import (Flask, render_template, request, redirect, url_for, flash, 
                   make_response, jsonify, abort)
from flask_sqlalchemy import SQLAlchemy
from flask_login import LoginManager, UserMixin, login_user, login_required, logout_user, current_user
from werkzeug.security import generate_password_hash, check_password_hash
from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill, Border, Side, Alignment
from reportlab.platypus import SimpleDocTemplate, Table, TableStyle, Paragraph, Spacer
from reportlab.lib.styles import getSampleStyleSheet
from reportlab.lib import colors
from reportlab.lib.units import inch
import logic

# --- CONFIGURATION ---
app = Flask(__name__)
app.config['SECRET_KEY'] = 'hclv-careernet-secure-key'
app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///hclv.db'
app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False
app.config['UPLOAD_FOLDER'] = 'static/uploads'

# Ensure directories exist
os.makedirs(app.config['UPLOAD_FOLDER'], exist_ok=True)
os.makedirs('data', exist_ok=True)

db = SQLAlchemy(app)
login_manager = LoginManager(app)
login_manager.login_view = 'login'

# --- DATABASE MODELS ---
class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(100), unique=True)
    password = db.Column(db.String(100))
    role = db.Column(db.String(20))

class Student(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(150))
    gender = db.Column(db.String(1))
    combination = db.Column(db.String(50)) 
    o_level_json = db.Column(db.Text)
    a_level_json = db.Column(db.Text)
    subsidiaries = db.Column(db.Integer, default=0)
    user_id = db.Column(db.Integer, db.ForeignKey('user.id'), nullable=True)
    class_level = db.Column(db.String(10))
    campus_choices = db.Column(db.Text)
    course_wishes = db.Column(db.Text)
    email = db.Column(db.String(100))
    phone = db.Column(db.String(20))
    theme_pref = db.Column(db.Text)

# CMS MODELS
class SiteContent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    key = db.Column(db.String(100), unique=True)
    value = db.Column(db.Text)

class SiteTheme(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    variable_name = db.Column(db.String(50), unique=True)
    value = db.Column(db.String(100))

@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))

# --- CONTEXT PROCESSOR ---
@app.context_processor
def inject_settings():
    content = {c.key: c.value for c in SiteContent.query.all()}
    theme = {t.variable_name: t.value for t in SiteTheme.query.all()}
    return dict(site_content=content, site_theme=theme)

# --- DECORATORS ---
def su_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role != 'SuperUser':
            flash('Super User privileges required.')
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

def admin_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not current_user.is_authenticated or current_user.role not in ['Administrator', 'SuperUser']:
            flash('Admin privileges required.')
            if current_user.is_authenticated and current_user.role == 'Student':
                return redirect(url_for('student_portal'))
            return redirect(url_for('login'))
        return f(*args, **kwargs)
    return decorated_function

# --- HELPER FUNCTIONS ---
def get_eligible_students_data(course_code):
    course = next((c for c in logic.COURSE_DATABASE if c['code'] == course_code), None)
    if not course: return None, None
    students = Student.query.all()
    eligible_data = []
    for s in students:
        s_data = {
            'a_levels': json.loads(s.a_level_json) if s.a_level_json else {},
            'o_levels': json.loads(s.o_level_json) if s.o_level_json else {},
            'gender': s.gender, 'subs': s.subsidiaries
        }
        a_level_weight = logic.compute_weight_for_course(s_data['a_levels'], course, s.gender, s.subsidiaries)
        if a_level_weight == 0: continue
        o_bonus = logic.calculate_olevel_bonus(s_data['o_levels'])
        total_weight = a_level_weight + o_bonus
        cutoff = course['cutoffs'].get(s.gender)
        status = "Not Qualified"
        gap = 0
        if cutoff:
            if total_weight >= cutoff: status = "Qualified"
            else:
                gap = round(cutoff - total_weight, 1)
                if gap <= 2.0: status = "Borderline"
        else: status = "N/A"
        eligible_data.append({
            'name': s.name, 'gender': s.gender, 'combination': s.combination,
            'o_bonus': o_bonus, 'total_weight': total_weight,
            'cutoff': cutoff, 'status': status, 'gap': gap
        })
    return course, eligible_data

# --- ROUTES ---

@app.route('/')
def index():
    return redirect(url_for('login'))

@app.route('/get_options')
def get_options():
    path = os.path.join(os.path.dirname(__file__), 'data', 'options.json')
    try:
        with open(path, 'r') as f:
            return jsonify(json.load(f))
    except:
        return jsonify({}), 404

# --- AUTH ---
@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        username = request.form.get('username')
        password = request.form.get('password')
        user = User.query.filter_by(username=username).first()
        if user and check_password_hash(user.password, password):
            login_user(user)
            if user.role == 'SuperUser': return redirect(url_for('su_dashboard'))
            elif user.role == 'Student': return redirect(url_for('student_portal'))
            else: return redirect(url_for('dashboard'))
        flash('Invalid credentials')
    return render_template('login.html')

@app.route('/logout')
@login_required
def logout():
    logout_user()
    return redirect(url_for('login'))

# --- REGISTRATION ---
@app.route('/register', methods=['GET', 'POST'])
def register():
    if request.method == 'POST':
        data = request.get_json()
        if User.query.filter_by(username=data.get('username')).first():
            return jsonify({'status': 'error', 'message': 'Username exists'}), 400
        hashed_pw = generate_password_hash(data.get('password'), method='scrypt')
        new_user = User(username=data.get('username'), password=hashed_pw, role='Student')
        db.session.add(new_user)
        db.session.commit()
        full_name = f"{data.get('last_name')} {data.get('first_name')}"
        new_profile = Student(
            name=full_name, user_id=new_user.id, gender=data.get('gender', 'M'),
            class_level=data.get('class'), combination=data.get('stream'),
            course_wishes=json.dumps(data.get('courses', [])),
            campus_choices=json.dumps(data.get('campuses', [])),
            a_level_json=json.dumps(data.get('a_subjects', {})),
            o_level_json=json.dumps(data.get('o_subjects', {})),
            email=data.get('email'), phone=data.get('phone'),
            theme_pref=json.dumps(data.get('theme', {}))
        )
        db.session.add(new_profile)
        db.session.commit()
        return jsonify({'status': 'success'})
    return render_template('register.html')

# --- STUDENT PORTAL ---
@app.route('/my_portal')
@login_required
def student_portal():
    if current_user.role != 'Student': return redirect(url_for('dashboard'))
    profile = Student.query.filter_by(user_id=current_user.id).first()
    if not profile:
        flash('Profile not found.')
        return render_template('student_portal.html', student=None)
    s_data = {
        'a_levels': json.loads(profile.a_level_json) if profile.a_level_json else {},
        'o_levels': json.loads(profile.o_level_json) if profile.o_level_json else {},
        'gender': profile.gender, 'subs': profile.subsidiaries
    }
    report, o_bonus = logic.get_student_report(s_data)
    return render_template('student_portal.html', student=profile, report=report, o_bonus=o_bonus)

# --- ADMIN DASHBOARD ---
@app.route('/dashboard')
@login_required
def dashboard():
    if current_user.role == 'Student': return redirect(url_for('student_portal'))
    students = Student.query.all()
    return render_template('dashboard.html', students=students, user=current_user, courses=logic.COURSE_DATABASE)

# --- ADMIN: CREATE ADMIN ---
@app.route('/admin/create_admin', methods=['GET', 'POST'])
@login_required
@admin_required
def create_admin():
    if request.method == 'POST':
        username = request.form.get('username')
        if User.query.filter_by(username=username).first():
            flash('Username exists.')
            return redirect(url_for('create_admin'))
        hashed_pw = generate_password_hash(request.form.get('password'), method='scrypt')
        db.session.add(User(username=username, password=hashed_pw, role='Administrator'))
        db.session.commit()
        flash('Admin created.')
        return redirect(url_for('dashboard'))
    return render_template('create_admin.html')

# --- STUDENT MANAGEMENT ---
@app.route('/student/add', methods=['GET', 'POST'])
@login_required
@admin_required
def add_student():
    if request.method == 'POST':
        name = request.form.get('name')
        gender = request.form.get('gender')
        combination = request.form.get('combination')
        subs = int(request.form.get('subsidiaries', 0))
        o_subs = request.form.getlist('o_sub')
        o_grades = request.form.getlist('o_grade')
        o_data = {o_subs[i]: o_grades[i] for i in range(len(o_subs)) if o_subs[i] and o_grades[i]}
        if not o_data:
            flash('At least one O-Level subject required.', 'error')
            return redirect(url_for('add_student'))
        a_subs = request.form.getlist('a_sub')
        a_grades = request.form.getlist('a_grade')
        a_data = {a_subs[i]: a_grades[i] for i in range(len(a_subs)) if a_subs[i] and a_grades[i]}
        student = Student(
            name=name, gender=gender, combination=combination,
            o_level_json=json.dumps(o_data), 
            a_level_json=json.dumps(a_data),
            subsidiaries=subs
        )
        db.session.add(student)
        db.session.commit()
        flash('Student added.')
        return redirect(url_for('dashboard'))
    return render_template('add_student.html')

@app.route('/student/edit/<int:student_id>', methods=['GET', 'POST'])
@login_required
@admin_required
def edit_student(student_id):
    student = db.session.get(Student, student_id)
    if request.method == 'POST':
        student.name = request.form.get('name')
        student.gender = request.form.get('gender')
        student.combination = request.form.get('combination')
        student.subsidiaries = int(request.form.get('subsidiaries', 0))
        o_subs = request.form.getlist('o_sub')
        o_grades = request.form.getlist('o_grade')
        student.o_level_json = json.dumps({o_subs[i]: o_grades[i] for i in range(len(o_subs)) if o_subs[i]})
        a_subs = request.form.getlist('a_sub')
        a_grades = request.form.getlist('a_grade')
        student.a_level_json = json.dumps({a_subs[i]: a_grades[i] for i in range(len(a_subs)) if a_subs[i]})
        db.session.commit()
        flash('Student updated.')
        return redirect(url_for('dashboard'))
    o_data = json.loads(student.o_level_json) if student.o_level_json else {}
    a_data = json.loads(student.a_level_json) if student.a_level_json else {}
    return render_template('edit_student.html', student=student, o_data=o_data, a_data=a_data)

@app.route('/analyze/<int:student_id>')
@login_required
@admin_required
def analyze(student_id):
    student = db.session.get(Student, student_id)
    s_data = {
        'a_levels': json.loads(student.a_level_json),
        'o_levels': json.loads(student.o_level_json),
        'gender': student.gender, 'subs': student.subsidiaries
    }
    report, o_bonus = logic.get_student_report(s_data)
    return render_template('analysis.html', student=student, report=report, o_bonus=o_bonus)

# --- SUPER USER: DASHBOARD ---
@app.route('/su/dashboard')
@login_required
@su_required
def su_dashboard():
    return render_template('su_dashboard.html')

# --- SUPER USER: CMS CONTENT ---
@app.route('/su/save_content', methods=['POST'])
@login_required
@su_required
def save_content():
    data = request.get_json()
    for k, v in data.items():
        item = SiteContent.query.filter_by(key=k).first()
        if item: item.value = v
        else:
            item = SiteContent(key=k, value=v)
            db.session.add(item)
    db.session.commit()
    return jsonify({'status': 'success'})

# --- SUPER USER: CMS THEME ---
@app.route('/su/save_theme', methods=['POST'])
@login_required
@su_required
def save_theme():
    data = request.get_json()
    for k, v in data.items():
        item = SiteTheme.query.filter_by(variable_name=k).first()
        if item: item.value = v
        else:
            item = SiteTheme(variable_name=k, value=v)
            db.session.add(item)
    db.session.commit()
    return jsonify({'status': 'success'})

# --- SUPER USER: CREATE USER ---
@app.route('/su/create_user', methods=['POST'])
@login_required
@su_required
def su_create_user():
    username = request.form.get('username')
    if User.query.filter_by(username=username).first():
        flash('Username exists.')
        return redirect(url_for('su_dashboard'))
    hashed_pw = generate_password_hash(request.form.get('password'), method='scrypt')
    db.session.add(User(username=username, password=hashed_pw, role=request.form.get('role')))
    db.session.commit()
    flash(f'{request.form.get("role")} created.')
    return redirect(url_for('su_dashboard'))

# --- SUPER USER: FILE MANAGEMENT (HTMX) ---
@app.route('/su/pages')
@login_required
@su_required
def su_list_pages():
    files = glob.glob('templates/*.html')
    file_names = [os.path.basename(f) for f in files]
    return render_template('partials/_page_list.html', pages=file_names)

@app.route('/su/get_page/<path:filename>')
@login_required
@su_required
def su_get_page(filename):
    safe_path = os.path.join('templates', filename)
    if not os.path.exists(safe_path): return "File not found", 404
    with open(safe_path, 'r') as f:
        content = f.read()
    return render_template('partials/_editor.html', filename=filename, content=content)

@app.route('/su/save_page/<path:filename>', methods=['POST'])
@login_required
@su_required
def su_save_page(filename):
    content = request.form.get('content')
    safe_path = os.path.join('templates', filename)
    try:
        with open(safe_path, 'w') as f:
            f.write(content)
        return "<div class='alert alert-success mt-2'>File saved successfully!</div>"
    except Exception as e:
        return f"<div class='alert alert-danger mt-2'>Error: {str(e)}</div>", 500

@app.route('/su/create_page', methods=['POST'])
@login_required
@su_required
def su_create_page():
    filename = request.form.get('filename')
    if not filename.endswith('.html'): filename += '.html'
    safe_path = os.path.join('templates', filename)
    if os.path.exists(safe_path):
        flash('File already exists.')
        return redirect(url_for('su_dashboard'))
    with open(safe_path, 'w') as f:
        f.write('{% extends "base.html" %}\n{% block app_content %}\n\n<!-- New Page Content -->\n\n{% endblock %}')
    flash(f'Page {filename} created.')
    return redirect(url_for('su_dashboard'))

# --- EXPORTS ---
@app.route('/export/course/<course_code>')
@login_required
@admin_required
def export_course_students(course_code):
    course, data = get_eligible_students_data(course_code)
    if not course:
        flash("Course not found.")
        return redirect(url_for('dashboard'))
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['Name', 'Gender', 'Comb', 'O-Bonus', 'Weight', 'Cutoff', 'Gap', 'Status'])
    for r in data: writer.writerow([r['name'], r['gender'], r['combination'], r['o_bonus'], r['total_weight'], r['cutoff'], r['gap'], r['status']])
    output.seek(0)
    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={course_code}_students.csv'
    response.headers['Content-type'] = 'text/csv'
    return response

@app.route('/export/course/<course_code>/pdf')
@login_required
@admin_required
def export_course_pdf(course_code):
    course, data = get_eligible_students_data(course_code)
    if not course: return redirect(url_for('dashboard'))
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(buffer, pagesize='letter')
    styles = getSampleStyleSheet()
    elements = [Paragraph("HCLV CareerNet Report", styles['Title']), Spacer(1, 0.2*inch)]
    table_data = [['Name', 'Gender', 'Weight', 'Status']]
    for r in data: table_data.append([r['name'], r['gender'], str(r['total_weight']), r['status']])
    t = Table(table_data)
    t.setStyle(TableStyle([
        ('BACKGROUND', (0, 0), (-1, 0), colors.HexColor('#002147')),
        ('TEXTCOLOR', (0, 0), (-1, 0), colors.whitesmoke),
        ('GRID', (0, 0), (-1, -1), 1, colors.black)
    ]))
    elements.append(t)
    doc.build(elements)
    buffer.seek(0)
    response = make_response(buffer.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={course_code}_report.pdf'
    response.headers['Content-type'] = 'application/pdf'
    return response

@app.route('/export/<int:student_id>')
@login_required
def export_report(student_id):
    student = db.session.get(Student, student_id)
    if current_user.role == 'Student' and student.user_id != current_user.id:
        flash('Permission denied')
        return redirect(url_for('student_portal'))
    s_data = {
        'a_levels': json.loads(student.a_level_json),
        'o_levels': json.loads(student.o_level_json),
        'gender': student.gender, 'subs': student.subsidiaries
    }
    report, o_bonus = logic.get_student_report(s_data)
    wb = Workbook()
    ws = wb.active
    ws.title = "Career Report"
    ws.append(['HCLV CareerNet Report'])
    ws.append([])
    ws.append(['Name:', student.name, 'Gender:', student.gender])
    ws.append([])
    ws.append(['Course', 'Code', 'Weight', 'Status'])
    for r in report: ws.append([r['course'], r['code'], r['weight'], r['status']])
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)
    response = make_response(output.getvalue())
    response.headers['Content-Disposition'] = f'attachment; filename={student.name}_report.xlsx'
    response.headers['Content-type'] = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    return response

# --- INIT DB ---
def create_initial_users():
    with app.app_context():
        db.create_all()
        if not User.query.filter_by(username='su2026').first():
            db.session.add(User(username='su2026', password=generate_password_hash('su123', method='scrypt'), role='SuperUser'))
        if not User.query.filter_by(username='admin').first():
            db.session.add(User(username='admin', password=generate_password_hash('admin123', method='scrypt'), role='Administrator'))
        if not SiteContent.query.first():
            db.session.add_all([
                SiteContent(key='site_title', value='HCLV CareerNet'),
                SiteContent(key='welcome_text', value='Begin Your Journey')
            ])
        if not SiteTheme.query.first():
            db.session.add_all([
                SiteTheme(variable_name='primary-color', value='#002147'),
                SiteTheme(variable_name='accent-color', value='#D4AF37'),
                SiteTheme(variable_name='font-family', value='Segoe UI')
            ])
        db.session.commit()
        print("Database initialized.")

if __name__ == '__main__':
    create_initial_users()
    app.run(debug=True)