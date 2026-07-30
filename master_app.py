"""
Master FastPing.It Application
==============================
Single file that integrates EVERYTHING and actually works
No bullshit, just functional integration
"""

from flask import Response
from functools import wraps
import redis
import time
import requests
import threading
import smtplib
from email.mime.text import MimeText
from datetime import datetime, timedelta
from typing import Dict, Optional, Tuple
import logging
from flask import Flask, request, render_template_string, redirect, url_for
from flask_cors import CORS
from dotenv import load_dotenv
from flask import jsonify, abort
import hmac
import hashlib
import json
import sqlite3
import uuid
import os
from db import SessionLocal, init_db
from models import Customer
from prometheus_client import Counter, generate_latest, CONTENT_TYPE_LATEST

app = Flask(__name__)
DB_PATH = os.getenv('DATABASE_URL', './data/fastping.db').replace('sqlite:///', '')
ADMIN_SECRET = os.getenv('ADMIN_SECRET', 'changeme')

# --- HTML Template ---
DASHBOARD_TEMPLATE = """
<!DOCTYPE html>
<html>
<head>
    <title>FastPing Admin Dashboard</title>
    <style>
        body { font-family: sans-serif; background: #111; color: #ddd; }
        table { border-collapse: collapse; width: 100%; margin-top: 1em; }
        th, td { border: 1px solid #444; padding: 8px; text-align: left; }
        tr:nth-child(even) { background-color: #222; }
        a { color: #0af; text-decoration: none; }
    </style>
</head>
<body>
<h1>FastPing Admin Dashboard</h1>
<p><a href="{{ url_for('admin_dashboard') }}">Refresh</a></p>
<table>
    <tr><th>ID</th><th>Email</th><th>API Key</th><th>Plan</th><th>Created</th><th>Actions</th></tr>
    {% for c in customers %}
    <tr>
        <td>{{ c[0] }}</td>
        <td>{{ c[1] }}</td>
        <td>{{ c[2] }}</td>
        <td>{{ c[3] }}</td>
        <td>{{ c[4] }}</td>
        <td>
            {% if c[2] %}
            <a href="{{ url_for('revoke_key', id=c[0], token=token) }}">Revoke</a>
            {% else %}
            <a href="{{ url_for('reinstate_key', id=c[0], token=token) }}">Reinstate</a>
            {% endif %}
            |
            <a href="{{ url_for('upgrade_plan', id=c[0], token=token) }}">Upgrade</a>
            |
            <a href="{{ url_for('downgrade_plan', id=c[0], token=token) }}">Downgrade</a>
            |
            <a href="{{ url_for('delete_account', id=c[0], token=token) }}" style="color:red">Delete</a>
        </td>
    </tr>
    {% endfor %}
</table>
</body>
</html>
"""

r = redis.Redis(host=os.getenv('REDIS_HOST', 'localhost'), port=int(os.getenv('REDIS_PORT', 6379)), decode_responses=True)

# --- DB Helpers ---
def get_db():
    return sqlite3.connect(DB_PATH)

# --- Simple Token Check ---
def check_token(token):
    return token == ADMIN_SECRET

# --- Routes ---

@app.route('/admin')
def admin_dashboard():
    token = request.args.get('token')
    if not check_token(token):
        return "Unauthorized", 403

    conn = get_db()
    c = conn.cursor()
    c.execute("SELECT id, email, api_key, plan, created_at FROM customers")
    customers = c.fetchall()
    conn.close()

    return render_template_string(DASHBOARD_TEMPLATE, customers=customers, token=token)

@app.route('/admin/revoke/<int:id>')
def revoke_key(id):
    token = request.args.get('token')
    if not check_token(token):
        return "Unauthorized", 403

    conn = get_db()
    c = conn.cursor()
    c.execute("UPDATE customers SET api_key=NULL WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect(url_for('admin_dashboard', token=token))

@app.route('/admin/reinstate/<int:id>')
def reinstate_key(id):
    token = request.args.get('token')
    if not check_token(token):
        return "Unauthorized", 403

    new_key = str(uuid.uuid4())
    conn = get_db()
    c = conn.cursor()
    c.execute("UPDATE customers SET api_key=? WHERE id=?", (new_key, id))
    conn.commit()
    conn.close()
    return redirect(url_for('admin_dashboard', token=token))

@app.route('/admin/upgrade/<int:id>')
def upgrade_plan(id):
    token = request.args.get('token')
    if not check_token(token):
        return "Unauthorized", 403

    conn = get_db()
    c = conn.cursor()
    c.execute("UPDATE customers SET plan='premium' WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect(url_for('admin_dashboard', token=token))

@app.route('/admin/downgrade/<int:id>')
def downgrade_plan(id):
    token = request.args.get('token')
    if not check_token(token):
        return "Unauthorized", 403

    conn = get_db()
    c = conn.cursor()
    c.execute("UPDATE customers SET plan='default' WHERE id=?", (id,))
    conn.commit()
    conn.close()
    return redirect(url_for('admin_dashboard', token=token))


@app.route('/webhook/paypal', methods=['POST'])
def paypal_webhook():
    signature = request.headers.get('Paypal-Transmission-Sig')
    payload = request.data

    expected_sig = hmac.new(
        PAYPAL_WEBHOOK_SECRET.encode(), payload, hashlib.sha256
    ).hexdigest()

    if signature != expected_sig:
        print("[WARNING] Webhook signature mismatch!")
        abort(403)

    event = request.json
    event_type = event.get('event_type')
    resource = event.get('resource', {})
    payer_email = resource.get('payer', {}).get('email_address') or resource.get('subscriber', {}).get('email_address')

    print(f"[INFO] Event: {event_type} | Email: {payer_email}")

    if not payer_email:
        return jsonify({"status": "ignored - no email"}), 200

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

def rate_limit(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        customer = getattr(request, 'customer', None)
        if not customer:
            return jsonify({"error": "Unauthorized"}), 401

        limit = 10   # default free tier limit
        window = 60  # seconds

        if customer.plan == "premium":
            limit = 1000  # or unlimited, tweak as desired

        key = f"rate:{customer.api_key}"
        current = r.get(key)

        if current and int(current) >= limit:
            return jsonify({"error": "Rate limit exceeded"}), 429

        if current:
            r.incr(key)
        else:
            r.set(key, 1, ex=window)

        return func(*args, **kwargs)
    return wrapper


REQUEST_COUNT = Counter('fastping_requests_total', 'Total Requests', ['endpoint', 'plan'])
ERROR_COUNT = Counter('fastping_errors_total', 'Total Errors', ['endpoint', 'error_type'])

    # --- Handle Different Events ---
    if event_type in ['CHECKOUT.ORDER.APPROVED', 'BILLING.SUBSCRIPTION.CREATED']:
        api_key = str(uuid.uuid4())
        c.execute("INSERT OR REPLACE INTO customers (email, api_key, plan, created_at) VALUES (?, ?, ?, ?)",
                  (payer_email, api_key, "default", datetime.utcnow().isoformat()))
        conn.commit()
        print(f"[INFO] Granted access to {payer_email} with API key {api_key}")

    elif event_type == 'PAYMENT.CAPTURE.REFUNDED':
        c.execute("DELETE FROM customers WHERE email = ?", (payer_email,))
        conn.commit()
        print(f"[INFO] Access revoked (refund) for {payer_email}")

    elif event_type == 'BILLING.SUBSCRIPTION.CANCELLED':
        c.execute("DELETE FROM customers WHERE email = ?", (payer_email,))
        conn.commit()
        print(f"[INFO] Access revoked (cancellation) for {payer_email}")

    elif event_type == 'CUSTOMER.CREDIT.ADDED':
        api_key = str(uuid.uuid4())
        c.execute("INSERT OR REPLACE INTO customers (email, api_key, plan, created_at) VALUES (?, ?, ?, ?)",
                  (payer_email, api_key, "credit", datetime.utcnow().isoformat()))
        conn.commit()
        print(f"[INFO] Manual credit applied to {payer_email}")

    elif event_type == 'CUSTOMER.DISPUTE.CREATED':
        c.execute("UPDATE customers SET plan = 'flagged' WHERE email = ?", (payer_email,))
        conn.commit()
        print(f"[INFO] Account flagged for dispute: {payer_email}")

    elif event_type == 'CUSTOMER.DISPUTE.RESOLVED':
        c.execute("UPDATE customers SET plan = 'default' WHERE email = ?", (payer_email,))
        conn.commit()
        print(f"[INFO] Dispute resolved, account restored: {payer_email}")

    else:
        print("[INFO] Event type ignored.")

    conn.close()
    return jsonify({"status": "processed"}), 200
app = Flask(__name__)

# Load secrets
PAYPAL_WEBHOOK_SECRET = os.getenv('PAYPAL_WEBHOOK_SECRET', 'changeme')

def require_api_key(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        api_key = request.headers.get("Authorization")
        
        if not api_key:
            return jsonify({"error": "Missing API key"}), 401

        session = SessionLocal()
        customer = session.query(Customer).filter_by(api_key=api_key).first()
        
        if not customer:
            session.close()
            return jsonify({"error": "Invalid API key"}), 403

        request.customer = customer  # Attach customer to request context
        session.close()
        return func(*args, **kwargs)
    
    return wrapper

# Database helper (adjust for SQLAlchemy if you're using that)
DB_PATH = os.getenv('DATABASE_URL', './data/fastping.db').replace('sqlite:///', '')

def init_db():
    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()
    c.execute('''CREATE TABLE IF NOT EXISTS customers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    email TEXT,
                    api_key TEXT,
                    plan TEXT,
                    created_at TEXT
                )''')
    conn.commit()
    conn.close()

init_db()

@app.route('/webhook/paypal', methods=['POST'])
def paypal_webhook():
    signature = request.headers.get('Paypal-Transmission-Sig')
    payload = request.data

    # Basic secret validation (expand this for full PayPal signature validation)
    expected_sig = hmac.new(
        PAYPAL_WEBHOOK_SECRET.encode(), payload, hashlib.sha256
    ).hexdigest()

    if signature != expected_sig:
        print("[WARNING] Webhook signature mismatch!")
        abort(403)

    event = request.json
    print(f"[INFO] Webhook received: {json.dumps(event, indent=2)}")

    event_type = event.get('event_type')
    payer_email = event.get('resource', {}).get('payer', {}).get('email_address')

    if event_type == 'CHECKOUT.ORDER.APPROVED' and payer_email:
        api_key = str(uuid.uuid4())
        plan = "default"

        conn = sqlite3.connect(DB_PATH)
        c = conn.cursor()
        c.execute("INSERT INTO customers (email, api_key, plan, created_at) VALUES (?, ?, ?, ?)", 
                  (payer_email, api_key, plan, datetime.utcnow().isoformat()))
        conn.commit()
        conn.close()

        print(f"[INFO] Customer {payer_email} added with API key {api_key}")
        return jsonify({"status": "success", "api_key": api_key}), 200


@app.route('/webhook/paypal', methods=['POST'])
def paypal_webhook():
    signature = request.headers.get('Paypal-Transmission-Sig')
    payload = request.data

    expected_sig = hmac.new(
        PAYPAL_WEBHOOK_SECRET.encode(), payload, hashlib.sha256
    ).hexdigest()

    if signature != expected_sig:
        print("[WARNING] Webhook signature mismatch!")
        abort(403)

    event = request.json
    event_type = event.get('event_type')
    resource = event.get('resource', {})
    payer_email = resource.get('payer', {}).get('email_address') or resource.get('subscriber', {}).get('email_address')

    print(f"[INFO] Event: {event_type} | Email: {payer_email}")

    if not payer_email:
        return jsonify({"status": "ignored - no email"}), 200

    conn = sqlite3.connect(DB_PATH)
    c = conn.cursor()

    # --- Handle Different Events ---
    if event_type in ['CHECKOUT.ORDER.APPROVED', 'BILLING.SUBSCRIPTION.CREATED']:
        api_key = str(uuid.uuid4())
        c.execute("INSERT OR REPLACE INTO customers (email, api_key, plan, created_at) VALUES (?, ?, ?, ?)",
                  (payer_email, api_key, "default", datetime.utcnow().isoformat()))
        conn.commit()
        print(f"[INFO] Granted access to {payer_email} with API key {api_key}")

    elif event_type == 'PAYMENT.CAPTURE.REFUNDED':
        c.execute("DELETE FROM customers WHERE email = ?", (payer_email,))
        conn.commit()
        print(f"[INFO] Access revoked (refund) for {payer_email}")

    elif event_type == 'BILLING.SUBSCRIPTION.CANCELLED':
        c.execute("DELETE FROM customers WHERE email = ?", (payer_email,))
        conn.commit()
        print(f"[INFO] Access revoked (cancellation) for {payer_email}")

    elif event_type == 'CUSTOMER.CREDIT.ADDED':
        api_key = str(uuid.uuid4())
        c.execute("INSERT OR REPLACE INTO customers (email, api_key, plan, created_at) VALUES (?, ?, ?, ?)",
                  (payer_email, api_key, "credit", datetime.utcnow().isoformat()))
        conn.commit()
        print(f"[INFO] Manual credit applied to {payer_email}")

    elif event_type == 'CUSTOMER.DISPUTE.CREATED':
        c.execute("UPDATE customers SET plan = 'flagged' WHERE email = ?", (payer_email,))
        conn.commit()
        print(f"[INFO] Account flagged for dispute: {payer_email}")

    elif event_type == 'CUSTOMER.DISPUTE.RESOLVED':
        c.execute("UPDATE customers SET plan = 'default' WHERE email = ?", (payer_email,))
        conn.commit()
        print(f"[INFO] Dispute resolved, account restored: {payer_email}")

    else:
        print("[INFO] Event type ignored.")

    conn.close()
    return jsonify({"status": "processed"}), 200



    return jsonify({"status": "ignored"}), 200

if __name__ == '__main__':
    app.run(host='0.0.0.0', port=9876)

@app.route('/api/v1/ping')
@require_api_key
@rate_limit
def ping():
    email = request.customer.email
    return jsonify({"message": f"Pong from FastPing.It to {email}!"})

# Load .env file
load_dotenv()

app = Flask(__name__)
CORS(app)

# Config from .env
app.config['SECRET_KEY'] = os.getenv('SECRET_KEY')
redis_host = os.getenv('REDIS_HOST', 'localhost')
redis_port = int(os.getenv('REDIS_PORT', '6379'))
paypal_secret = os.getenv('PAYPAL_WEBHOOK_SECRET')
database_url = os.getenv('DATABASE_URL', 'sqlite:///data/fastping.db')

print(f"[INFO] Redis connecting to {redis_host}:{redis_port}")
print(f"[INFO] Database URL: {database_url}")

# Setup logging
logging.basicConfig(level=logging.INFO, format='%(asctime)s - %(levelname)s - %(message)s')
logger = logging.getLogger(__name__)

app = Flask(__name__)

# Try Redis, fallback to memory if not available
try:
    redis_client = redis.Redis(host='localhost', port=6379, db=0, decode_responses=True)
    redis_client.ping()
    REDIS_AVAILABLE = True
    logger.info("Redis connected")
except:
    REDIS_AVAILABLE = False
    logger.warning("Redis not available - using memory cache")

# Database setup
DB_PATH = 'fastping_master.db'

def init_master_database():
    """Initialize complete database schema"""
    conn = sqlite3.connect(DB_PATH)
    cursor = conn.cursor()

app = Flask(__name__)
init_db()

@app.route('/api/v1/ping')
def ping():
    return jsonify({"message": "pong"})

@app.route('/api/v1/create', methods=['POST'])
def create_customer():
    data = request.json
    email = data.get("email")

    if not email:
        return jsonify({"error": "Email required"}), 400

    session = SessionLocal()
    existing = session.query(Customer).filter_by(email=email).first()

    if existing:
        return jsonify({"error": "Customer exists"}), 409

    api_key = str(uuid.uuid4())
    new_cust = Customer(email=email, api_key=api_key)
    session.add(new_cust)
    session.commit()
    session.close()

    return jsonify({"api_key": api_key}), 200

    # Customers table (main customer data)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS customers (
            customer_id TEXT PRIMARY KEY,
            email TEXT UNIQUE NOT NULL,
            company_name TEXT,
            plan_type TEXT DEFAULT 'basic',
            status TEXT DEFAULT 'active',
            api_key TEXT UNIQUE NOT NULL,
            monthly_quota INTEGER DEFAULT 10000,
            current_usage INTEGER DEFAULT 0,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            last_login TIMESTAMP,
            paypal_subscription_id TEXT,
            notes TEXT
        )
    ''')
    
    # IP Whitelist (for proxy access)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS ip_whitelist (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT NOT NULL,
            ip_address TEXT NOT NULL,
            rate_limit INTEGER DEFAULT 100,
            created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            expires_at TIMESTAMP,
            is_active BOOLEAN DEFAULT 1,
            FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
        )
    ''')
    
    # Usage logs (for billing and analytics)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS usage_logs (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            customer_id TEXT NOT NULL,
            api_key TEXT,
            endpoint TEXT NOT NULL,
            method TEXT DEFAULT 'GET',
            ip_address TEXT,
            response_time_ms REAL,
            status_code INTEGER DEFAULT 200,
            success BOOLEAN DEFAULT 1,
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            bytes_transferred INTEGER DEFAULT 0,
            FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
        )
    ''')
    
    # PayPal transactions (for payment tracking)
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS paypal_transactions (
            transaction_id TEXT PRIMARY KEY,
            customer_id TEXT,
            paypal_payment_id TEXT UNIQUE NOT NULL,
            amount REAL NOT NULL,
            currency TEXT DEFAULT 'USD',
            plan_type TEXT NOT NULL,
            status TEXT DEFAULT 'completed',
            timestamp TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            FOREIGN KEY (customer_id) REFERENCES customers (customer_id)
        )
    ''')
    
    # Rate limiting
    cursor.execute('''
        CREATE TABLE IF NOT EXISTS rate_limits (
            api_key TEXT PRIMARY KEY,
            requests_count INTEGER DEFAULT 0,
            window_start TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
            daily_count INTEGER DEFAULT 0,
            daily_reset TIMESTAMP DEFAULT CURRENT_TIMESTAMP
        )
    ''')
    
    conn.commit()
    conn.close()
    logger.info("Database initialized")

@app.route('/api/v1/ping')
@require_api_key
def ping():
    email = request.customer.email
    return jsonify({"message": f"Pong from FastPing.It to {email}!"})

@app.route('/metrics')
def metrics():
    return generate_latest(), 200, {'Content-Type': CONTENT_TYPE_LATEST}

class FastPingCore:
    """Core functionality - customer management, rate limiting, etc."""
    
    def __init__(self):
        self.cache = {}
        
    def create_customer(self, email: str, plan_type: str, paypal_payment_id: str = None) -> Tuple[bool, str]:
        """Create new customer with API key"""
        try:
            customer_id = f"cust_{uuid.uuid4().hex[:12]}"
            api_key = f"fpk_{uuid.uuid4().hex}"
            
            # Plan quotas
            quotas = {'basic': 10000, 'premium': 50000, 'enterprise': 200000}
            monthly_quota = quotas.get(plan_type, 10000)
            
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            cursor.execute('''
                INSERT INTO customers 
                (customer_id, email, plan_type, api_key, monthly_quota)
                VALUES (?, ?, ?, ?, ?)
            ''', (customer_id, email, plan_type, api_key, monthly_quota))
            
            # Add to IP whitelist (allow from any IP for API access)
            cursor.execute('''
                INSERT INTO ip_whitelist 
                (customer_id, ip_address, rate_limit)
                VALUES (?, ?, ?)
            ''', (customer_id, '0.0.0.0/0', 100 if plan_type == 'basic' else 500))
            
            # Record PayPal transaction if provided
            if paypal_payment_id:
                amounts = {'basic': 29.99, 'premium': 99.99, 'enterprise': 299.99}
                cursor.execute('''
                    INSERT INTO paypal_transactions 
                    (transaction_id, customer_id, paypal_payment_id, amount, plan_type)
                    VALUES (?, ?, ?, ?, ?)
                ''', (str(uuid.uuid4()), customer_id, paypal_payment_id, amounts.get(plan_type, 29.99), plan_type))
            
            conn.commit()
            conn.close()
            
            logger.info(f"Customer created: {email} -> {customer_id}")
            return True, {'customer_id': customer_id, 'api_key': api_key}
            
        except Exception as e:
            logger.error(f"Failed to create customer: {e}")
            return False, str(e)
    
    def validate_api_key(self, api_key: str) -> Tuple[bool, Optional[Dict]]:
        """Validate API key and return customer info"""
        try:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            cursor.execute('''
                SELECT customer_id, email, plan_type, status, monthly_quota, current_usage
                FROM customers WHERE api_key = ? AND status = 'active'
            ''', (api_key,))
            
            result = cursor.fetchone()
            conn.close()
            
            if result:
                return True, {
                    'customer_id': result[0],
                    'email': result[1],
                    'plan_type': result[2],
                    'status': result[3],
                    'monthly_quota': result[4],
                    'current_usage': result[5]
                }
            
            return False, None
            
        except Exception as e:
            logger.error(f"API key validation failed: {e}")
            return False, None
    
    def check_rate_limit(self, api_key: str, plan_type: str) -> Tuple[bool, Dict]:
        """Check if request is within rate limits"""
        try:
            limits = {'basic': 100, 'premium': 500, 'enterprise': 2000}
            limit = limits.get(plan_type, 100)
            
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            now = datetime.now()
            
            cursor.execute('''
                SELECT requests_count, window_start FROM rate_limits WHERE api_key = ?
            ''', (api_key,))
            
            result = cursor.fetchone()
            
            if result:
                requests_count, window_start_str = result
                window_start = datetime.fromisoformat(window_start_str)
                
                # Reset if window expired
                if now - window_start > timedelta(minutes=1):
                    requests_count = 0
                    window_start = now
                
                if requests_count >= limit:
                    conn.close()
                    return False, {'error': 'Rate limit exceeded', 'limit': limit}
                
                # Update count
                cursor.execute('''
                    UPDATE rate_limits 
                    SET requests_count = ?, window_start = ?
                    WHERE api_key = ?
                ''', (requests_count + 1, window_start.isoformat(), api_key))
                
            else:
                # First request
                cursor.execute('''
                    INSERT INTO rate_limits (api_key, requests_count, window_start)
                    VALUES (?, 1, ?)
                ''', (api_key, now.isoformat()))
                requests_count = 0
            
            conn.commit()
            conn.close()
            
            return True, {'remaining': limit - (requests_count + 1)}
            
        except Exception as e:
            logger.error(f"Rate limit check failed: {e}")
            return False, {'error': 'Rate limit check failed'}
    
    def log_usage(self, customer_id: str, api_key: str, endpoint: str, method: str, 
                  response_time_ms: float, status_code: int = 200, success: bool = True):
        """Log API usage"""
        try:
            conn = sqlite3.connect(DB_PATH)
            cursor = conn.cursor()
            
            cursor.execute('''
                INSERT INTO usage_logs 
                (customer_id, api_key, endpoint, method, response_time_ms, status_code, success, ip_address)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ''', (customer_id, api_key, endpoint, method, response_time_ms, status_code, success, 
                 request.remote_addr if 'request' in globals() else 'unknown'))
            
            # Update customer usage count
            cursor.execute('''
                UPDATE customers SET current_usage = current_usage + 1 WHERE customer_id = ?
            ''', (customer_id,))
            
            conn.commit()
            conn.close()
            
        except Exception as e:
            logger.error(f"Usage logging failed: {e}")

# Core instance
core = FastPingCore()

def require_api_key(f):
    """Decorator for API key authentication"""
    @wraps(f)
    def decorated_function(*args, **kwargs):
        start_time = time.time()
        
        # Get API key
        api_key = request.headers.get('Authorization')
        if api_key and api_key.startswith('Bearer '):
            api_key = api_key[7:]
        else:
            api_key = request.args.get('api_key')
        
        if not api_key:
            return jsonify({'error': 'API key required'}), 401
        
        # Validate API key
        is_valid, customer_info = core.validate_api_key(api_key)
        if not is_valid:
            return jsonify({'error': 'Invalid API key'}), 401
        
        # Check rate limits
        rate_ok, rate_info = core.check_rate_limit(api_key, customer_info['plan_type'])
        if not rate_ok:
            return jsonify(rate_info), 429
        
        # Store in request context
        request.customer_info = customer_info
        request.api_key = api_key
        request.start_time = start_time
        
        # Execute endpoint
        result = f(*args, **kwargs)
        
        # Log usage
        response_time = (time.time() - start_time) * 1000
        status_code = result.status_code if hasattr(result, 'status_code') else 200
        
        core.log_usage(
            customer_info['customer_id'], api_key, request.endpoint,
            request.method, response_time, status_code, status_code < 400
        )

        def require_api_key(func):
            @wraps(func)
            def wrapper(*args, **kwargs):
                api_key = request.headers.get("Authorization")
                endpoint = request.path

                if not api_key:
                    ERROR_COUNT.labels(endpoint=endpoint, error_type="missing_key").inc()
                    return jsonify({"error": "Missing API key"}), 401

                session = SessionLocal()
                customer = session.query(Customer).filter_by(api_key=api_key).first()

                if not customer:
                    ERROR_COUNT.labels(endpoint=endpoint, error_type="invalid_key").inc()
                    session.close()
                    return jsonify({"error": "Invalid API key"}), 403

                request.customer = customer
                session.close()
                return func(*args, **kwargs)
            return wrapper
        
        return result
    
    return decorated_function

print("Script is running...")

if __name__ == '__main__':
    print("In main block...")
    logger.info("Starting FastPing.It Master Application")

# API ENDPOINTS
@app.route('/api/v1/ping', methods=['GET'])
@require_api_key
def api_ping():
    """Ultra-fast ping"""
    return jsonify({
        'status': 'success',
        'message': 'pong',
        'timestamp': time.time(),
        'response_time_ms': (time.time() - request.start_time) * 1000,
        'server': 'FastPing.It'
    })

@app.route('/api/v1/test', methods=['GET', 'POST'])
@require_api_key
def api_test():
    """Full request analysis"""
    return jsonify({
        'status': 'success',
        'method': request.method,
        'headers': dict(request.headers),
        'client_ip': request.remote_addr,
        'data_received': request.get_json() if request.is_json else dict(request.form),
        'customer_plan': request.customer_info['plan_type'],
        'processing_time_ms': (time.time() - request.start_time) * 1000,
        'timestamp': datetime.now().isoformat()
    })

@app.route('/webhook/paypal', methods=['POST'])
def paypal_webhook():
    """Handle PayPal payment notifications"""
    try:
        webhook_data = request.get_json()
        event_type = webhook_data.get('event_type')
        resource = webhook_data.get('resource', {})
        
        logger.info(f"PayPal webhook received: {event_type}")
        
        if event_type in ['PAYMENT.SALE.COMPLETED', 'BILLING.SUBSCRIPTION.ACTIVATED']:
            # Extract customer info from PayPal data
            payer_info = resource.get('payer_info', {}) or resource.get('subscriber', {})
            email = payer_info.get('email_address') or payer_info.get('email')
            payment_id = resource.get('id')
            
            if email and payment_id:
                # Determine plan based on amount (rough logic)
                amount = float(resource.get('amount', {}).get('total', 0))
                if amount >= 299:
                    plan_type = 'enterprise'
                elif amount >= 99:
                    plan_type = 'premium'
                else:
                    plan_type = 'basic'
                
                # Create customer account
                success, result = core.create_customer(email, plan_type, payment_id)
                
                if success:
                    logger.info(f"Auto-created customer: {email} -> {plan_type}")
                    return jsonify({'status': 'success', 'customer_created': True})
                else:
                    logger.error(f"Failed to create customer: {result}")
        
        return jsonify({'status': 'processed'})
        
    except Exception as e:
        logger.error(f"PayPal webhook failed: {e}")
        return jsonify({'error': 'Webhook processing failed'}), 500

@app.route('/')
def index():
    return "<h1>FastPing.It</h1><p>API is running! Check /api/v1/ping</p><p>Admin: <a href='/admin/stats'>Stats</a></p>"

@app.route('/admin/stats')
def admin_stats():
    """Simple admin dashboard"""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        
        # Get basic stats
        cursor.execute('SELECT COUNT(*) FROM customers')
        total_customers = cursor.fetchone()[0]
        
        cursor.execute('SELECT COUNT(*) FROM usage_logs WHERE timestamp > ?', 
                      [(datetime.now() - timedelta(hours=24)).isoformat()])
        requests_24h = cursor.fetchone()[0]
        
        cursor.execute('SELECT plan_type, COUNT(*) FROM customers GROUP BY plan_type')
        plan_breakdown = cursor.fetchall()
        
        conn.close()
        
        return f"""
        <h1>FastPing.It Admin</h1>
        <h2>Quick Stats</h2>
        <p>Total Customers: {total_customers}</p>
        <p>Requests (24h): {requests_24h}</p>
        <h3>Plans:</h3>
        <ul>
        {''.join([f'<li>{plan}: {count}</li>' for plan, count in plan_breakdown])}
        </ul>
        <p><a href="/admin/customers">View Customers</a></p>
        """
        
    except Exception as e:
        return f"Error: {e}"

@app.route('/health')
def health_check():
    """System health check"""
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM customers')
        customer_count = cursor.fetchone()[0]
        conn.close()
        
        return jsonify({
            'status': 'healthy',
            'timestamp': datetime.now().isoformat(),
            'database': 'connected',
            'customers': customer_count,
            'version': '1.0.0'
        })
        
    except Exception as e:
        return jsonify({
            'status': 'unhealthy',
            'error': str(e),
            'timestamp': datetime.now().isoformat()
        }), 500

if __name__ == '__main__':
    logger.info("Starting FastPing.It Master Application")
    
    # Initialize database
    init_master_database()
    
    # Create test customer if none exist
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM customers')
        if cursor.fetchone()[0] == 0:
            success, result = core.create_customer('test@fastping.it', 'premium', 'test_payment_123')
            if success:
                logger.info(f"Test customer created with API key: {result['api_key']}")
        conn.close()
    except Exception as e:
        logger.error(f"Test customer creation failed: {e}")

        @app.route('/api/v1/ping')
        @require_api_key
        @rate_limit
        def ping():
            plan = request.customer.plan
            REQUEST_COUNT.labels(endpoint="/api/v1/ping", plan=plan).inc()
            return jsonify({"message": f"Pong from FastPing.It to {request.customer.email}!"})
    
    logger.info("FastPing.It is ready!")
    logger.info("Admin dashboard: http://localhost:9876/admin/stats")
    logger.info("Health check: http://localhost:9876/health")
    logger.info("API endpoint: http://localhost:9876/api/v1/ping")
    
    app.run(host='0.0.0.0', port=9876, debug=True)

if __name__ == '__main__':
    logger.info("Starting FastPing.It Master Application")
    
    # Initialize database
    init_master_database()
    
    # Create test customer if none exist
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM customers')
        if cursor.fetchone()[0] == 0:
            success, result = core.create_customer('test@fastping.it', 'premium', 'test_payment_123')
            if success:
                logger.info(f"Test customer created with API key: {result['api_key']}")
        conn.close()
    except Exception as e:
        logger.error(f"Test customer creation failed: {e}")
    
    logger.info("FastPing.It is ready!")
    logger.info("Admin dashboard: http://localhost:9876/admin/stats")
    logger.info("Health check: http://localhost:9876/health")
    logger.info("API endpoint: http://localhost:9876/api/v1/ping")
    
    app.run(host='0.0.0.0', port=9876, debug=True)
    
    
    print("=== DEBUG: About to check __name__ ===")
print(f"=== DEBUG: __name__ = {__name__} ===")

@app.route('/admin/delete/<int:id>')
def delete_account(id):
    token = request.args.get('token')
    if not check_token(token):
        return "Unauthorized", 403

    conn = get_db()
    c = conn.cursor()
    c.execute("DELETE FROM customers WHERE id=?", (id,))
    conn.commit()
    conn.close()
    print(f"[INFO] Account ID {id} deleted by admin.")
    return redirect(url_for('admin_dashboard', token=token))

if __name__ == '__main__':
    print("=== DEBUG: Inside main block ===")
    
    print("=== DEBUG: About to start logging ===")
    logger.info("Starting FastPing.It Master Application")
    
    print("=== DEBUG: About to init database ===")
    init_master_database()
    
    print("=== DEBUG: About to create test customer ===")
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('SELECT COUNT(*) FROM customers')
        if cursor.fetchone()[0] == 0:
            success, result = core.create_customer('test@fastping.it', 'premium', 'test_payment_123')
            if success:
                logger.info(f"Test customer created with API key: {result['api_key']}")
        conn.close()
    except Exception as e:
        print(f"=== DEBUG: Test customer error: {e} ===")
        logger.error(f"Test customer creation failed: {e}")
    
    print("=== DEBUG: About to start Flask ===")
    logger.info("FastPing.It is ready!")
    logger.info("Admin dashboard: http://localhost:9876/admin/stats")
    logger.info("Health check: http://localhost:9876/health")
    logger.info("API endpoint: http://localhost:9876/api/v1/ping")
    
    print("=== DEBUG: About to call app.run ===")
    app.run(host='0.0.0.0', port=9876, debug=True)
    print("=== DEBUG: app.run finished ===")
else:
    print("=== DEBUG: NOT in main block ===")