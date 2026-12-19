import os
from datetime import date
from functools import wraps
import pymysql
from flask import Flask, render_template, request, redirect, url_for, session, flash, abort
from werkzeug.security import generate_password_hash, check_password_hash

app = Flask(__name__)
app.secret_key = os.getenv("SECRET_KEY", "change-this-secret")


def q(sql, args=(), one=False):
    con = pymysql.connect(host=os.getenv("DB_HOST", "localhost"), user=os.getenv("DB_USER", "root"),
                          password=os.getenv("DB_PASS", ""), database=os.getenv("DB_NAME", "campus_rentify"),
                          cursorclass=pymysql.cursors.DictCursor, autocommit=True)
    try:
        with con.cursor() as c:
            c.execute(sql, args)
            if sql.lstrip().upper().startswith("SELECT"):
                return c.fetchone() if one else c.fetchall()
            return c.lastrowid
    finally:
        con.close()


def login_required(*roles):
    def deco(f):
        @wraps(f)
        def w(*a, **k):
            if "uid" not in session:
                flash("Log in to continue.")
                return redirect(url_for("login"))
            if roles and session["role"] not in roles:
                abort(403)
            return f(*a, **k)
        return w
    return deco


def conflict(pid, start, end, exclude=0):
    """True if an approved booking overlaps the requested dates."""
    return q("SELECT id FROM bookings WHERE product_id=%s AND status='approved' "
             "AND start_date<=%s AND end_date>=%s AND id<>%s", (pid, end, start, exclude), one=True)


@app.route("/")
def index():
    s = request.args.get("q", "").strip()
    cat = request.args.get("category", "")
    sort = request.args.get("sort", "new")
    sql = ("SELECT p.*, c.name AS category FROM products p JOIN categories c ON c.id=p.category_id "
           "WHERE p.available=1 AND (p.name LIKE %s OR p.description LIKE %s)")
    args = [f"%{s}%"] * 2
    if cat:
        sql += " AND p.category_id=%s"
        args.append(cat)
    sql += {"low": " ORDER BY p.price_per_day", "high": " ORDER BY p.price_per_day DESC"}.get(sort, " ORDER BY p.id DESC")
    return render_template("index.html", products=q(sql, args), categories=q("SELECT * FROM categories"),
                           s=s, cat=cat, sort=sort)


@app.route("/register", methods=["GET", "POST"])
def register():
    if request.method == "POST":
        f = request.form
        role = f.get("role") if f.get("role") in ("customer", "owner") else "customer"
        if len(f["password"]) < 6:
            flash("Password must be at least 6 characters.")
        elif q("SELECT id FROM users WHERE email=%s", (f["email"].lower(),), one=True):
            flash("That email is already registered. Log in instead.")
        else:
            q("INSERT INTO users (name,email,password_hash,college_id,department,role) VALUES (%s,%s,%s,%s,%s,%s)",
              (f["name"].strip(), f["email"].lower(), generate_password_hash(f["password"]),
               f["college_id"].strip(), f["department"].strip(), role))
            flash("Account created. You can log in now.")
            return redirect(url_for("login"))
    return render_template("auth.html", mode="register")


@app.route("/login", methods=["GET", "POST"])
def login():
    if request.method == "POST":
        u = q("SELECT * FROM users WHERE email=%s", (request.form["email"].lower(),), one=True)
        if u and check_password_hash(u["password_hash"], request.form["password"]):
            session.update(uid=u["id"], name=u["name"], role=u["role"])
            return redirect(url_for({"owner": "owner", "admin": "admin"}.get(u["role"], "index")))
        flash("Email or password is incorrect.")
    return render_template("auth.html", mode="login")


@app.route("/logout")
def logout():
    session.clear()
    return redirect(url_for("index"))


@app.route("/product/<int:pid>", methods=["GET", "POST"])
def product(pid):
    p = q("SELECT p.*, u.name AS owner, c.name AS category FROM products p JOIN users u ON u.id=p.owner_id "
          "JOIN categories c ON c.id=p.category_id WHERE p.id=%s", (pid,), one=True) or abort(404)
    if request.method == "POST":
        if session.get("role") != "customer":
            flash("Log in as a customer to book.")
            return redirect(url_for("login"))
        try:
            s, e = date.fromisoformat(request.form["start"]), date.fromisoformat(request.form["end"])
        except ValueError:
            flash("Choose a start and end date.")
            return redirect(request.url)
        if s < date.today() or e < s:
            flash("Dates can't be in the past, and the end date must not be before the start date.")
        elif conflict(pid, s, e):
            flash("Those dates are already booked. Pick different dates.")
        else:
            days = (e - s).days + 1
            q("INSERT INTO bookings (product_id,customer_id,start_date,end_date,total) VALUES (%s,%s,%s,%s,%s)",
              (pid, session["uid"], s, e, days * p["price_per_day"]))
            flash("Request sent. The owner will review it.")
            return redirect(url_for("my_bookings"))
        return redirect(request.url)
    booked = q("SELECT start_date,end_date FROM bookings WHERE product_id=%s AND status='approved' "
               "AND end_date>=CURDATE() ORDER BY start_date", (pid,))
    return render_template("product.html", p=p, booked=booked, today=date.today())


@app.route("/my-bookings")
@login_required("customer")
def my_bookings():
    rows = q("SELECT b.*, p.name AS product, p.pickup_location FROM bookings b JOIN products p ON p.id=b.product_id "
             "WHERE b.customer_id=%s ORDER BY b.id DESC", (session["uid"],))
    return render_template("bookings.html", rows=rows)


@app.route("/owner")
@login_required("owner")
def owner():
    prods = q("SELECT * FROM products WHERE owner_id=%s ORDER BY id DESC", (session["uid"],))
    reqs = q("SELECT b.*, p.name AS product, u.name AS customer, u.college_id, u.department FROM bookings b JOIN products p ON p.id=b.product_id "
             "JOIN users u ON u.id=b.customer_id WHERE p.owner_id=%s ORDER BY b.id DESC", (session["uid"],))
    return render_template("owner.html", prods=prods, reqs=reqs, categories=q("SELECT * FROM categories"))


@app.route("/owner/add", methods=["POST"])
@login_required("owner")
def add_product():
    f = request.form
    q("INSERT INTO products (owner_id,category_id,name,description,image_url,pickup_location,price_per_day) VALUES (%s,%s,%s,%s,%s,%s,%s)",
      (session["uid"], f["category"], f["name"].strip(), f["description"].strip(), f["image_url"].strip(),
       f["pickup"].strip(), f["price"]))
    flash("Product listed.")
    return redirect(url_for("owner"))


@app.route("/product/<int:pid>/<action>", methods=["POST"])
@login_required("owner", "admin")
def product_action(pid, action):
    p = q("SELECT * FROM products WHERE id=%s", (pid,), one=True) or abort(404)
    if session["role"] != "admin" and p["owner_id"] != session["uid"]:
        abort(403)
    if action == "delete":
        q("DELETE FROM products WHERE id=%s", (pid,))
        flash("Product removed.")
    elif action == "toggle":
        q("UPDATE products SET available=1-available WHERE id=%s", (pid,))
    return redirect(url_for("admin" if session["role"] == "admin" else "owner"))


@app.route("/booking/<int:bid>/<action>", methods=["POST"])
@login_required("owner")
def booking_action(bid, action):
    b = q("SELECT b.*, p.owner_id FROM bookings b JOIN products p ON p.id=b.product_id WHERE b.id=%s",
          (bid,), one=True) or abort(404)
    if b["owner_id"] != session["uid"] or action not in ("approve", "reject"):
        abort(403)
    if action == "approve" and conflict(b["product_id"], b["start_date"], b["end_date"], bid):
        flash("Can't approve: these dates overlap an approved booking.")
    else:
        q("UPDATE bookings SET status=%s WHERE id=%s", ("approved" if action == "approve" else "rejected", bid))
    return redirect(url_for("owner"))


@app.route("/admin")
@login_required("admin")
def admin():
    stats = q("SELECT (SELECT COUNT(*) FROM users) AS users, (SELECT COUNT(*) FROM products) AS products, "
              "(SELECT COUNT(*) FROM bookings) AS bookings, "
              "(SELECT COALESCE(SUM(total),0) FROM bookings WHERE status='approved') AS revenue", one=True)
    return render_template("admin.html", stats=stats,
        users=q("SELECT id,name,email,college_id,department,role,created_at FROM users ORDER BY id DESC"),
        prods=q("SELECT p.id,p.name,p.price_per_day,u.name AS owner FROM products p JOIN users u ON u.id=p.owner_id ORDER BY p.id DESC"),
        rows=q("SELECT b.*, p.name AS product, u.name AS customer FROM bookings b JOIN products p ON p.id=b.product_id "
               "JOIN users u ON u.id=b.customer_id ORDER BY b.id DESC"))


def ensure_admin():
    if not q("SELECT id FROM users WHERE role='admin'", one=True):
        q("INSERT INTO users (name,email,password_hash,role) VALUES ('Admin','admin@rentify.com',%s,'admin')",
          (generate_password_hash("admin123"),))


if __name__ == "__main__":
    ensure_admin()
    app.run(debug=True)
