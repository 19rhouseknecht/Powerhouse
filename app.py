import os
import secrets
import time
import calendar
import json
import base64
import hashlib
import re
import unicodedata
import stat
import threading
import math
import shutil
import zipfile
import lighting
import scheduling
import billing
import quickbooks as qbo
import pricelists
from difflib import SequenceMatcher
from functools import wraps
from urllib.parse import quote as url_quote, quote_plus, urljoin, urlsplit
import ipaddress
from html import unescape
from datetime import datetime, date, timedelta, timezone

from markupsafe import Markup, escape
from flask import Flask, render_template, request, redirect, url_for, flash, session, abort, send_from_directory, jsonify, g, has_request_context
from flask_sqlalchemy import SQLAlchemy
from flask_login import (
    LoginManager, UserMixin, login_user, logout_user,
    login_required, current_user, login_url,
)
from werkzeug.security import generate_password_hash, check_password_hash
from werkzeug.utils import secure_filename
from sqlalchemy import text
from sqlalchemy import event as sa_event
import httpx
from bs4 import BeautifulSoup
from cryptography.fernet import Fernet, InvalidToken

try:
    from openai import OpenAI as _OpenAIClient
except ImportError:
    _OpenAIClient = None

AI_DEFAULT_TIMEOUT = 180          # seconds: no AI call may tie up the site longer, unless it says its own (shorter) limit


def _limited_openai(**kwargs):
    """The OpenAI client, never waiting forever: the library's own default is 10 minutes with 2 retries, long enough to
    tie up a web worker (and every save waiting behind it) for half an hour."""
    kwargs.setdefault("timeout", AI_DEFAULT_TIMEOUT)
    kwargs.setdefault("max_retries", 0)
    return _OpenAIClient(**kwargs)


OpenAI = _limited_openai if _OpenAIClient is not None else None

basedir = os.path.abspath(os.path.dirname(__file__))

app = Flask(__name__)
app.config["SECRET_KEY"] = os.environ.get("SECRET_KEY", "change-this-in-production")
app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///" + os.path.join(basedir, "instance", "app.db")
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False
# a page that has to write while another one (or Caden in the background) is mid-save waits up to 30 s instead of failing at 5 s
app.config["SQLALCHEMY_ENGINE_OPTIONS"] = {"connect_args": {"timeout": 30}}
app.config["MAX_CONTENT_LENGTH"] = 32 * 1024 * 1024        # a service with step pictures (the page shrinks phone photos first)

os.makedirs(os.path.join(basedir, "instance"), exist_ok=True)

db = SQLAlchemy(app)

login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Please log in to continue."


# ---------------- Models ----------------

class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    username = db.Column(db.String(80), unique=True, nullable=False)
    password_hash = db.Column(db.String(255), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow)
    role_id = db.Column(db.Integer, db.ForeignKey("role.id"), nullable=True, index=True)
    hourly_rate = db.Column(db.Float, nullable=False, default=0)
    theme = db.Column(db.String(10), nullable=False, default="")             # '' = Modern (the default) · 'dark' = the classic dark look
    role = db.relationship("Role", backref="users")

    @property
    def look(self):
        return "dark" if self.theme == "dark" else "modern"

    def set_password(self, raw_password):
        self.password_hash = generate_password_hash(raw_password)

    def check_password(self, raw_password):
        return check_password_hash(self.password_hash, raw_password)

    def can(self, permission):
        return bool(self.role and (self.role.is_admin or getattr(self.role, permission, False)))


class Role(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(80), unique=True, nullable=False)
    is_admin = db.Column(db.Boolean, nullable=False, default=False)
    view_quoting = db.Column(db.Boolean, nullable=False, default=True)
    view_pricing = db.Column(db.Boolean, nullable=False, default=False)
    view_services = db.Column(db.Boolean, nullable=False, default=True)
    view_clients = db.Column(db.Boolean, nullable=False, default=True)
    view_jobs = db.Column(db.Boolean, nullable=False, default=True)
    view_schedule = db.Column(db.Boolean, nullable=False, default=True)
    view_all_schedules = db.Column(db.Boolean, nullable=False, default=False)
    view_time = db.Column(db.Boolean, nullable=False, default=True)
    view_all_timesheets = db.Column(db.Boolean, nullable=False, default=False)
    view_tasks = db.Column(db.Boolean, nullable=False, default=True)
    view_training = db.Column(db.Boolean, nullable=False, default=True)
    view_finance = db.Column(db.Boolean, nullable=False, default=False)
    view_expenses = db.Column(db.Boolean, nullable=False, default=True)
    view_sales = db.Column(db.Boolean, nullable=False, default=True)
    manage_users = db.Column(db.Boolean, nullable=False, default=False)
    manage_agents = db.Column(db.Boolean, nullable=False, default=False)


class Service(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(160), nullable=False)
    category = db.Column(db.String(100), nullable=False, default="General")
    description = db.Column(db.Text, nullable=False, default="")
    example_quantity = db.Column(db.String(80), nullable=False, default="1 job")
    drawing_filename = db.Column(db.String(255))
    estimated_labor_hours = db.Column(db.Float, nullable=False, default=0)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    has_steps = db.Column(db.Boolean, nullable=False, default=False)          # "This service has step-by-step instructions"
    drawing_spots_json = db.Column(db.Text, nullable=False, default="")       # where each part is on the drawing: {spot_key: [{x, y}]} in % of the picture
    info_json = db.Column(db.Text, nullable=False, default="")                # 1.61.0: information lines, no cost: ["Permit and inspection included", …]
    client_lines_json = db.Column(db.Text, nullable=False, default="")        # 1.88.0: the office's own wording for the client, used over Caden's
    markets = db.Column(db.String(20), nullable=False, default="both")        # 1.65.0: residential · commercial · both (which quotes may use it)
    # 1.74.0: options of one Service (the user, Dec 11, 2026: "each service should have options that you should be able to swap between or
    # duplicate an option to a second option that would have slightly different parts. and then each option gets a sort order 10 20 30 so
    # that the auto quoter would know that one is more premium than the other"). Each option is a Service of its own (its own parts, labor,
    # tools, steps); options share option_group_id (the first Service's id). NULL = a Service with no other options.
    option_group_id = db.Column(db.Integer, nullable=True, index=True)
    option_name = db.Column(db.String(60), nullable=False, default="")
    option_sort = db.Column(db.Integer, nullable=False, default=10)          # 10 · 20 · 30: higher is more premium
    # 1.83.0: labor from the parts (the user, Dec 11, 2026: "the total labor hours to be a calculation of all the parts and materials with their
    # time per whatever ... dont delete the labor hours i have typed for each service just call it like proposed time and the calculated one actual
    # time"). estimated_labor_hours is the Proposed time (typed); calculated_labor_hours is Σ part quantity × its Pricing Sheet labor per unit.
    # Quotes charge the Proposed time until this switch is on for the Service (the user chose a switch per Service).
    use_calculated_labor = db.Column(db.Boolean, nullable=False, default=False)
    items = db.relationship("ServiceItem", backref=db.backref("service", lazy="joined"), cascade="all, delete-orphan", order_by="ServiceItem.position", lazy="selectin")
    tools = db.relationship("ServiceTool", backref="service", cascade="all, delete-orphan", order_by="ServiceTool.position", lazy="selectin")
    steps = db.relationship("ServiceStep", backref="service", cascade="all, delete-orphan", order_by="ServiceStep.position")

    @property
    def example_total(self):
        return self.material_total + self.labor_total

    @property
    def drawing_spots(self):
        try:
            value = json.loads(self.drawing_spots_json or "{}")
        except ValueError:
            return {}
        return value if isinstance(value, dict) else {}

    @property
    def info_lines(self):
        try:
            value = json.loads(self.info_json or "[]")
        except ValueError:
            return []
        return [str(v) for v in value if str(v).strip()] if isinstance(value, list) else []

    @property
    def client_lines(self):
        """1.88.0: the office's client-facing wording for this Service (many lines), used on a quote over Caden's own."""
        try:
            value = json.loads(self.client_lines_json or "[]")
        except ValueError:
            return []
        return [str(v).strip() for v in value if str(v).strip()] if isinstance(value, list) else []

    @property
    def drawing_is_picture(self):
        return bool(self.drawing_filename) and not self.drawing_filename.lower().endswith(".pdf")

    @property
    def material_total(self):
        return self.item_material_total + self.rental_total

    @property
    def item_material_total(self):
        return sum((item.quantity or 0) * item.current_unit_price for item in self.items)

    @property
    def rental_total(self):
        return sum(tool.current_cost for tool in self.tools)

    @property
    def calculated_labor_hours(self):
        """The Calculated time: every part's quantity × its labor per unit on the Pricing Sheet (a part not on the sheet adds none)."""
        return sum((item.quantity or 0) * (item.current_labor_hours or 0) for item in self.items)

    @property
    def parts_without_labor(self):
        """The parts that add no time to the Calculated time yet (no labor per unit on the Pricing Sheet)."""
        return [item for item in self.items if not item.current_labor_hours]

    @property
    def labor_hours(self):
        """The hours a quote charges for one of this Service: the Calculated time once switched on, else the Proposed time."""
        return self.calculated_labor_hours if self.use_calculated_labor else (self.estimated_labor_hours or 0)

    @property
    def labor_total(self):
        return self.labor_hours * get_labor_rate()


class ServiceRender(db.Model):
    """"After the upgrade": a photo of the existing install and the AI's picture of it after this service, with where each
    of the service's parts is in that picture (hotspots, % of the picture, found by the AI)."""
    id = db.Column(db.Integer, primary_key=True)
    service_id = db.Column(db.Integer, db.ForeignKey("service.id"), nullable=False, index=True)
    photo_filename = db.Column(db.String(255), nullable=False)
    image_filename = db.Column(db.String(255), nullable=False, default="")
    hotspots_json = db.Column(db.Text, nullable=False, default="")          # [{"part": name, "x", "y", "w", "h", "note"}]
    parts_json = db.Column(db.Text, nullable=False, default="")             # the parts list it was drawn with
    status = db.Column(db.String(20), nullable=False, default="working")    # working · done · failed
    error = db.Column(db.String(400), nullable=False, default="")
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    finished_at = db.Column(db.DateTime, nullable=True)
    service = db.relationship("Service", backref=db.backref("renders", order_by="ServiceRender.created_at.desc()", cascade="all, delete-orphan"))
    created_by = db.relationship("User")

    @property
    def hotspots(self):
        try:
            value = json.loads(self.hotspots_json or "[]")
        except ValueError:
            return []
        return value if isinstance(value, list) else []

    @property
    def parts(self):
        try:
            value = json.loads(self.parts_json or "[]")
        except ValueError:
            return []
        return value if isinstance(value, list) else []


class ServiceStep(db.Model):
    """One step of a service's step-by-step instructions: a title, what to do, and a picture."""
    id = db.Column(db.Integer, primary_key=True)
    service_id = db.Column(db.Integer, db.ForeignKey("service.id"), nullable=False, index=True)
    position = db.Column(db.Integer, nullable=False, default=0)
    title = db.Column(db.String(200), nullable=False, default="")
    body = db.Column(db.Text, nullable=False, default="")
    image_filename = db.Column(db.String(255))


class PriceItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(180), nullable=False)
    lookup_key = db.Column(db.String(180), unique=True, nullable=False, index=True)
    category = db.Column(db.String(100), nullable=False, default="General")
    unit = db.Column(db.String(40), nullable=False, default="ea")
    price = db.Column(db.Float, nullable=False, default=0)
    labor_hours_per_unit = db.Column(db.Float, nullable=False, default=0)
    cooper_part_number = db.Column(db.String(100), nullable=False, default="")
    notes = db.Column(db.String(255), nullable=False, default="")
    active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    image_path = db.Column(db.String(255), nullable=False, default="")       # under static/uploads/price-items/
    client_line = db.Column(db.String(300), nullable=False, default="")      # 1.88.0: the office's one line of client-facing wording, used over Caden's

    @property
    def light_lumens(self):
        """Lumens typed on the Pricing Sheet, else read from the name ("... 1200 lm"), else None. Never estimated."""
        return self.lumens if self.lumens else lighting.lumens_from_name(self.name)
    image_source = db.Column(db.String(20), nullable=False, default="")      # '' · 'cooper' (captured by the listener) · 'upload'
    picture_asked_at = db.Column(db.DateTime, nullable=True)                 # when a page last asked the office listener for its picture
    lumens = db.Column(db.Float, nullable=True)                               # a light's output; blank = read from its name when it says
    lumens_source = db.Column(db.String(20), nullable=False, default="")      # '' · 'typed' (never overwritten) · 'cooper'
    specs_json = db.Column(db.Text, nullable=False, default="")               # everything Cooper's product page lists: {label: value}
    product_url = db.Column(db.String(400), nullable=False, default="")       # Cooper's product page
    specs_at = db.Column(db.DateTime, nullable=True)                          # when Cooper's details were last read
    dup_key = db.Column(db.String(180), nullable=True, index=True)            # 1.82.0: duplicate_name_key(name), kept by the flush hook
    part_key = db.Column(db.String(100), nullable=True, index=True)           # 1.82.0: canonical_part_number(cooper_part_number)

    @property
    def specs(self):
        try:
            value = json.loads(self.specs_json or "{}")
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    # 1.84.1: loaded only when read (the Pricing Sheet's page asks for its rows' links at once). Loading them with every item made a
    # Service save read every other Service using the same parts, which took minutes on the live site.
    service_links = db.relationship("ServiceItemPricingLink", backref=db.backref("price_item", lazy="joined"), cascade="all, delete-orphan", lazy="select")
    quote_lines = db.relationship("QuoteOptionService", back_populates="price_item")
    supplier_parts = db.relationship("SupplierPartNumber", backref="price_item", cascade="all, delete-orphan", order_by="SupplierPartNumber.supplier", lazy="selectin")

    @property
    def linked_services(self):
        """Return each linked Service once, sorted for Pricing Sheet display."""
        services = {
            link.service_item.service.id: link.service_item.service
            for link in self.service_links
            if link.service_item and link.service_item.service
        }
        return sorted(services.values(), key=lambda service: service.name.casefold())


class SupplierPartNumber(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    price_item_id = db.Column(db.Integer, db.ForeignKey("price_item.id"), nullable=False, index=True)
    supplier = db.Column(db.String(100), nullable=False, default="Cooper Electric")
    part_number = db.Column(db.String(120), nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    part_key = db.Column(db.String(120), nullable=True, index=True)           # 1.82.0: canonical_part_number(part_number)
    supplier_key = db.Column(db.String(100), nullable=True)                   # 1.82.0: canonical_item_name(supplier)
    __table_args__ = (db.UniqueConstraint("price_item_id", "supplier", "part_number", name="uq_price_item_supplier_part"),)


class SupplierCredential(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    supplier = db.Column(db.String(60), unique=True, nullable=False, index=True)
    username = db.Column(db.String(180), nullable=False)
    encrypted_password = db.Column(db.Text, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    last_tested_at = db.Column(db.DateTime, nullable=True)
    last_test_ok = db.Column(db.Boolean, nullable=True)
    last_error = db.Column(db.String(255), nullable=False, default="")


class PriceSyncBatch(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    supplier = db.Column(db.String(60), nullable=False, default="cooper")
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    applied_at = db.Column(db.DateTime, nullable=True)
    created_by = db.relationship("User")
    rows = db.relationship("PriceSyncRow", backref="batch", cascade="all, delete-orphan", order_by="PriceSyncRow.id")
    run = db.relationship("PriceSyncRun", backref="batch", uselist=False, cascade="all, delete-orphan")


class PriceSyncRun(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.Integer, db.ForeignKey("price_sync_batch.id"), unique=True, nullable=False, index=True)
    status = db.Column(db.String(30), nullable=False, default="queued")
    current = db.Column(db.Integer, nullable=False, default=0)
    total = db.Column(db.Integer, nullable=False, default=0)
    activity_log = db.Column(db.Text, nullable=False, default="[]")
    error_message = db.Column(db.String(255), nullable=False, default="")
    only_zero_prices = db.Column(db.Boolean, nullable=False, default=False)
    item_ids_json = db.Column(db.Text, nullable=False, default="")          # "Get selected prices": just these items
    mode = db.Column(db.String(20), nullable=False, default="")             # '' prices · 'catalog' add Cooper's items
    limit_items = db.Column(db.Integer, nullable=False, default=0)          # catalog: new items this run may add (0 = no limit)
    cart_json = db.Column(db.Text, nullable=False, default="")              # cart: {job_id, order_id, cart_name, items: [...]}
    search_json = db.Column(db.Text, nullable=False, default="")            # 1.59.0 search: {q, item_ids, found, skipped, asked_by}
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)

    @property
    def item_ids(self):
        try:
            value = json.loads(self.item_ids_json or "[]")
            return [int(v) for v in value if isinstance(v, int) or str(v).isdigit()]
        except ValueError:
            return []


class PriceSyncRow(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.Integer, db.ForeignKey("price_sync_batch.id"), nullable=False, index=True)
    price_item_id = db.Column(db.Integer, db.ForeignKey("price_item.id"), nullable=False, index=True)
    part_number = db.Column(db.String(100), nullable=False)
    old_price = db.Column(db.Float, nullable=False)
    new_price = db.Column(db.Float, nullable=True)
    matched_name = db.Column(db.String(255), nullable=False, default="")
    status = db.Column(db.String(30), nullable=False, default="pending")
    message = db.Column(db.String(255), nullable=False, default="")
    price_item = db.relationship("PriceItem")


class ServiceItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    service_id = db.Column(db.Integer, db.ForeignKey("service.id"), nullable=False, index=True)
    name = db.Column(db.String(180), nullable=False)
    quantity = db.Column(db.Float, nullable=False, default=1)
    unit = db.Column(db.String(40), nullable=False, default="ea")
    unit_price = db.Column(db.Float, nullable=False, default=0)
    notes = db.Column(db.String(255), nullable=False, default="")
    position = db.Column(db.Integer, nullable=False, default=0)
    pricing_link = db.relationship("ServiceItemPricingLink", backref=db.backref("service_item", lazy="joined"), uselist=False, cascade="all, delete-orphan", lazy="selectin")

    @property
    def spot_key(self):
        """What its marks on the drawing are kept under: its Pricing Sheet item, else its name (so they survive an edit)."""
        return f"p{self.pricing_link.price_item_id}" if self.pricing_link else "n" + (canonical_item_name(self.name) or str(self.id))[:80]

    @property
    def catalog_item(self):
        return self.pricing_link.price_item if self.pricing_link else None

    @property
    def current_name(self):
        return self.catalog_item.name if self.catalog_item else self.name

    @property
    def current_unit(self):
        return self.catalog_item.unit if self.catalog_item else self.unit

    @property
    def current_unit_price(self):
        return self.catalog_item.price if self.catalog_item else (self.unit_price or 0)

    @property
    def current_labor_hours(self):
        """1.83.0: labor per unit, from its Pricing Sheet item (a part not on the sheet has none)."""
        return (self.catalog_item.labor_hours_per_unit or 0) if self.catalog_item else 0


class ServiceItemPricingLink(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    service_item_id = db.Column(db.Integer, db.ForeignKey("service_item.id"), unique=True, nullable=False, index=True)
    price_item_id = db.Column(db.Integer, db.ForeignKey("price_item.id"), nullable=False, index=True)


class ToolCatalog(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(180), nullable=False)
    lookup_key = db.Column(db.String(180), unique=True, nullable=False, index=True)
    tool_type = db.Column(db.String(80), nullable=False, default="Other")
    rental_cost = db.Column(db.Float, nullable=False, default=0)
    notes = db.Column(db.String(255), nullable=False, default="")
    active = db.Column(db.Boolean, nullable=False, default=True, index=True)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    service_links = db.relationship("ServiceTool", back_populates="catalog_tool")


class ServiceTool(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    service_id = db.Column(db.Integer, db.ForeignKey("service.id"), nullable=False, index=True)
    tool_id = db.Column(db.Integer, db.ForeignKey("tool_catalog.id", ondelete="SET NULL"), nullable=True, index=True)
    name = db.Column(db.String(180), nullable=False)
    tool_type = db.Column(db.String(80), nullable=False, default="Other")
    rental_cost = db.Column(db.Float, nullable=False, default=0)
    notes = db.Column(db.String(255), nullable=False, default="")
    is_critical = db.Column(db.Boolean, nullable=False, default=False)
    position = db.Column(db.Integer, nullable=False, default=0)
    catalog_tool = db.relationship("ToolCatalog", back_populates="service_links")

    @property
    def current_name(self):
        return self.catalog_tool.name if self.catalog_tool else self.name

    @property
    def current_type(self):
        return self.catalog_tool.tool_type if self.catalog_tool else (self.tool_type or "Other")

    @property
    def current_cost(self):
        cost = self.catalog_tool.rental_cost if self.catalog_tool else self.rental_cost
        return max(cost or 0, 0) if self.current_type.casefold() == "rental" else 0


class CompanySetting(db.Model):
    key = db.Column(db.String(100), primary_key=True)
    value = db.Column(db.Text, nullable=False, default="")


class FlowChart(db.Model):
    """Power House Flow: the business drawn as a flow chart. Stands apart from everything else."""
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(120), nullable=False, default="Power House Flow")
    data_json = db.Column(db.Text, nullable=False, default="")
    version = db.Column(db.Integer, nullable=False, default=0)
    updated_at = db.Column(db.DateTime, nullable=True)
    updated_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    updated_by = db.relationship("User")


class CalebMessage(db.Model):
    """One line of a person's conversation with Ask Caleb. "New conversation" sets cleared; nothing is deleted."""
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)
    content = db.Column(db.Text, nullable=False)
    looked_up = db.Column(db.Text, nullable=False, default="")       # what Caleb looked at for this answer, one per line
    cleared = db.Column(db.Boolean, nullable=False, default=False, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


class GeneratorUpgrade(db.Model):
    """A generator upgrade saved to a job (Generators -> Upgrading). inputs_json reopens it on the page."""
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    inputs_json = db.Column(db.Text, nullable=False, default="{}")
    summary = db.Column(db.Text, nullable=False, default="")
    total = db.Column(db.Float, nullable=True)
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    job = db.relationship("Job", backref=db.backref("generator_upgrades", order_by="GeneratorUpgrade.created_at.desc()"))
    created_by = db.relationship("User")

    @property
    def inputs(self):
        try:
            value = json.loads(self.inputs_json or "{}")
            return {k: v for k, v in value.items() if k != "job_id"} if isinstance(value, dict) else {}
        except ValueError:
            return {}


class JobNote(db.Model):
    """A note on a job, with any pictures taken with it (Jobs -> a job -> Notes)."""
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    body = db.Column(db.Text, nullable=False, default="")
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    job = db.relationship("Job", backref=db.backref("notes", order_by="JobNote.created_at.desc()", cascade="all, delete-orphan"))
    created_by = db.relationship("User")
    photos = db.relationship("JobNotePhoto", backref="note", cascade="all, delete-orphan", order_by="JobNotePhoto.id")


class JobNotePhoto(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    note_id = db.Column(db.Integer, db.ForeignKey("job_note.id"), nullable=False, index=True)
    original_name = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)


class GeneratorSizing(db.Model):
    """A generator sizing saved to a job (Generators -> Sizing)."""
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    inputs_json = db.Column(db.Text, nullable=False, default="{}")
    required_kw = db.Column(db.Float, nullable=False, default=0)
    model = db.Column(db.String(40), nullable=False, default="")
    summary = db.Column(db.Text, nullable=False, default="")
    created_by_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="SET NULL"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    job = db.relationship("Job", backref=db.backref("generator_sizings", order_by="GeneratorSizing.created_at.desc()"))
    created_by = db.relationship("User")

    @property
    def inputs(self):
        try:
            return json.loads(self.inputs_json or "{}")
        except ValueError:
            return {}


class Release(db.Model):
    """One deploy of a build onto the live site (Settings -> Releases)."""
    id = db.Column(db.Integer, primary_key=True)
    sha = db.Column(db.String(40), nullable=False, default="", index=True)
    version = db.Column(db.String(40), nullable=False, default="")
    title = db.Column(db.String(255), nullable=False, default="")
    notes = db.Column(db.Text, nullable=False, default="")
    author = db.Column(db.String(120), nullable=False, default="")
    committed_at = db.Column(db.DateTime, nullable=True)
    source = db.Column(db.String(20), nullable=False, default="manual")      # auto, manual, rollback, snapshot
    status = db.Column(db.String(20), nullable=False, default="running")     # running, live, replaced, failed
    by_label = db.Column(db.String(120), nullable=False, default="")
    started_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    finished_at = db.Column(db.DateTime, nullable=True)
    files_changed = db.Column(db.Integer, nullable=False, default=0)
    files_removed = db.Column(db.Integer, nullable=False, default=0)
    db_backup = db.Column(db.String(255), nullable=False, default="")
    zip_path = db.Column(db.String(255), nullable=False, default="")
    message = db.Column(db.Text, nullable=False, default="")

    @property
    def short(self):
        return self.sha[:7] if self.sha else "snapshot"

    @property
    def label(self):
        return self.version or self.short


class AiAgent(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    name = db.Column(db.String(100), nullable=False)
    role = db.Column(db.String(180), nullable=False, default="Quoting AI Agent")
    identity = db.Column(db.Text, nullable=False, default="")
    prompt = db.Column(db.Text, nullable=False, default="")
    active = db.Column(db.Boolean, nullable=False, default=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    knowledge_entries = db.relationship("AgentKnowledge", backref="agent", cascade="all, delete-orphan", order_by="AgentKnowledge.title")
    reference_files = db.relationship("AgentReferenceFile", backref="agent", cascade="all, delete-orphan", order_by="AgentReferenceFile.original_name")


class AgentKnowledge(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    agent_id = db.Column(db.Integer, db.ForeignKey("ai_agent.id"), nullable=False, index=True)
    title = db.Column(db.String(180), nullable=False)
    category = db.Column(db.String(100), nullable=False, default="General")
    content = db.Column(db.Text, nullable=False)
    active = db.Column(db.Boolean, nullable=False, default=True)


class AgentReferenceFile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    agent_id = db.Column(db.Integer, db.ForeignKey("ai_agent.id"), nullable=False, index=True)
    original_name = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)
    extracted_text = db.Column(db.Text, nullable=False, default="")
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


class LaborProposalBatch(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    reference_file_id = db.Column(db.Integer, db.ForeignKey("agent_reference_file.id"), nullable=True, index=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    status = db.Column(db.String(30), nullable=False, default="pending", index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    approved_at = db.Column(db.DateTime, nullable=True)
    reference_file = db.relationship("AgentReferenceFile")
    created_by = db.relationship("User")
    lines = db.relationship("LaborProposalLine", backref="batch", cascade="all, delete-orphan", order_by="LaborProposalLine.id")


class LaborProposalLine(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    batch_id = db.Column(db.Integer, db.ForeignKey("labor_proposal_batch.id"), nullable=False, index=True)
    price_item_id = db.Column(db.Integer, db.ForeignKey("price_item.id", ondelete="SET NULL"), nullable=True, index=True)
    item_name = db.Column(db.String(180), nullable=False)
    unit = db.Column(db.String(40), nullable=False, default="ea")
    current_hours = db.Column(db.Float, nullable=False, default=0)
    proposed_hours = db.Column(db.Float, nullable=False, default=0)
    confidence = db.Column(db.String(20), nullable=False, default="medium")
    rationale = db.Column(db.Text, nullable=False, default="")
    source_excerpt = db.Column(db.Text, nullable=False, default="")
    approved = db.Column(db.Boolean, nullable=False, default=False)
    price_item = db.relationship("PriceItem")


class MikeMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    user = db.relationship("User")


class ClockSession(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    clock_in = db.Column(db.DateTime, nullable=False, default=datetime.utcnow, index=True)
    clock_out = db.Column(db.DateTime, nullable=True)
    notes = db.Column(db.String(255), nullable=False, default="")
    jobber_id = db.Column(db.String(80), nullable=False, default="", index=True)   # brought over from a Jobber time sheet entry
    user = db.relationship("User", backref=db.backref("clock_sessions", order_by="ClockSession.clock_in.desc()"))
    visits = db.relationship("JobVisit", backref="clock_session", cascade="all, delete-orphan", order_by="JobVisit.started_at")

    @property
    def end_time(self):
        return self.clock_out or datetime.utcnow()

    @property
    def total_seconds(self):
        return max((self.end_time - self.clock_in).total_seconds(), 0)

    @property
    def visit_seconds(self):
        return sum(visit.total_seconds for visit in self.visits)

    @property
    def general_seconds(self):
        return max(self.total_seconds - self.visit_seconds, 0)


class JobScheduleVisit(db.Model):
    """A visit on the schedule (from Jobber): when, who, done or not. Times are UTC, like the time clock."""
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    jobber_id = db.Column(db.String(80), nullable=False, default="", index=True)
    title = db.Column(db.String(180), nullable=False, default="")
    start_at = db.Column(db.DateTime, nullable=True, index=True)
    end_at = db.Column(db.DateTime, nullable=True)
    completed_at = db.Column(db.DateTime, nullable=True)
    people_json = db.Column(db.Text, nullable=False, default="")             # ["Mike Smith", …] as named in Jobber
    user_ids_json = db.Column(db.Text, nullable=False, default="")           # the site users they are, where matched
    job = db.relationship("Job", backref=db.backref("schedule_visits", order_by="JobScheduleVisit.start_at", cascade="all, delete-orphan", lazy="selectin"))

    @property
    def people(self):
        try:
            value = json.loads(self.people_json or "[]")
        except ValueError:
            return []
        return value if isinstance(value, list) else []

    @property
    def user_ids(self):
        try:
            value = json.loads(self.user_ids_json or "[]")
        except ValueError:
            return []
        return [int(v) for v in value if str(v).isdigit()] if isinstance(value, list) else []


class JobVisit(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    clock_session_id = db.Column(db.Integer, db.ForeignKey("clock_session.id"), nullable=False, index=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    started_at = db.Column(db.DateTime, nullable=False, default=datetime.utcnow)
    ended_at = db.Column(db.DateTime, nullable=True)
    notes = db.Column(db.String(255), nullable=False, default="")
    hourly_rate = db.Column(db.Float, nullable=False, default=0)
    job = db.relationship("Job", backref=db.backref("visits", order_by="JobVisit.started_at.desc()", lazy="selectin"))

    @property
    def total_seconds(self):
        return max(((self.ended_at or datetime.utcnow()) - self.started_at).total_seconds(), 0)


TASK_STATUSES = {"todo": "To Do", "in_progress": "In Progress", "completed": "Completed"}


class WorkTask(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(180), nullable=False)
    description = db.Column(db.Text, nullable=False, default="")
    category = db.Column(db.String(100), nullable=False, default="General")
    status = db.Column(db.String(30), nullable=False, default="todo", index=True)
    priority = db.Column(db.String(20), nullable=False, default="normal")
    assigned_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    due_date = db.Column(db.Date, nullable=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    completed_at = db.Column(db.DateTime, nullable=True)
    assigned_user = db.relationship("User", foreign_keys=[assigned_user_id], backref="assigned_tasks")
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


BUG_STATUSES = {"open": "Open", "in_progress": "In Progress", "completed": "Completed"}
BUG_PRIORITIES = {"low": "Low", "normal": "Normal", "high": "High", "critical": "Critical"}


class BugReport(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(180), nullable=False)
    description = db.Column(db.Text, nullable=False)
    area = db.Column(db.String(100), nullable=False, default="General")
    page_url = db.Column(db.String(500), nullable=False, default="")
    priority = db.Column(db.String(20), nullable=False, default="normal", index=True)
    status = db.Column(db.String(30), nullable=False, default="open", index=True)
    resolution_notes = db.Column(db.Text, nullable=False, default="")
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    completed_at = db.Column(db.DateTime, nullable=True)
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])


class TaskAgentMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    user = db.relationship("User", backref=db.backref("task_agent_messages", cascade="all, delete-orphan", order_by="TaskAgentMessage.created_at"))


class Training(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    title = db.Column(db.String(180), nullable=False)
    provider = db.Column(db.String(180), nullable=False, default="")
    category = db.Column(db.String(100), nullable=False, default="General")
    training_date = db.Column(db.Date, nullable=True)
    attendees = db.Column(db.String(255), nullable=False, default="")
    description = db.Column(db.Text, nullable=False, default="")
    notes = db.Column(db.Text, nullable=False, default="")
    ai_summary = db.Column(db.Text, nullable=False, default="")
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    created_by = db.relationship("User")
    files = db.relationship("TrainingFile", backref="training", cascade="all, delete-orphan", order_by="TrainingFile.uploaded_at")
    messages = db.relationship("TrainingMessage", backref="training", cascade="all, delete-orphan", order_by="TrainingMessage.created_at")


class TrainingFile(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    training_id = db.Column(db.Integer, db.ForeignKey("training.id"), nullable=False, index=True)
    original_name = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)
    mime_type = db.Column(db.String(120), nullable=False, default="")
    extracted_text = db.Column(db.Text, nullable=False, default="")
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    @property
    def is_image(self):
        return self.mime_type.startswith("image/")


class TrainingMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    training_id = db.Column(db.Integer, db.ForeignKey("training.id"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


JOB_STATUSES = [
    ("new_request", "New request"),
    ("review_scheduled", "Site review scheduled"),
    ("working_quote", "Working up quote"),
    ("quote_scheduled", "Quote presentation scheduled"),
    ("awaiting_decision", "Awaiting client decision"),
    ("approved", "Approved — needs scheduling"),
    ("scheduled", "Work scheduled"),
    ("active", "Work in progress"),
    ("completed", "Completed"),
    ("declined", "Declined / closed"),
]
JOB_STATUS_LABELS = dict(JOB_STATUSES)


class Client(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    first_name = db.Column(db.String(100), nullable=False)
    last_name = db.Column(db.String(100), nullable=False)
    email = db.Column(db.String(180), nullable=False, default="")
    phone = db.Column(db.String(50), nullable=False, default="")
    address_line1 = db.Column(db.String(180), nullable=False, default="")
    address_line2 = db.Column(db.String(180), nullable=False, default="")
    city = db.Column(db.String(100), nullable=False, default="")
    state = db.Column(db.String(40), nullable=False, default="PA")
    postal_code = db.Column(db.String(20), nullable=False, default="")
    notes = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, nullable=True, default=datetime.utcnow, onupdate=datetime.utcnow)
    company_name = db.Column(db.String(180), nullable=False, default="")
    other_contacts = db.Column(db.Text, nullable=False, default="")       # extra phones and emails, one per line
    tags = db.Column(db.String(255), nullable=False, default="")
    lead_source = db.Column(db.String(120), nullable=False, default="")
    jobber_id = db.Column(db.String(80), nullable=False, default="", index=True)
    jobber_url = db.Column(db.String(255), nullable=False, default="")
    jobber_raw = db.Column(db.Text, nullable=False, default="")           # the whole Jobber record, as it was pulled
    jobber_synced_at = db.Column(db.DateTime, nullable=True)
    jobs = db.relationship("Job", backref=db.backref("client", lazy="joined"), cascade="all, delete-orphan", order_by="Job.created_at.desc()", lazy="selectin")
    properties = db.relationship("ClientProperty", backref="client", cascade="all, delete-orphan", order_by="ClientProperty.id")

    @property
    def balance_due(self):
        """What this client owes now across their jobs (invoices sent and not paid)."""
        return round(sum(job.balance_due for job in self.jobs), 2)

    @property
    def full_name(self):
        name = f"{self.first_name} {self.last_name}".strip()
        if self.company_name and self.company_name != name:
            return f"{name} ({self.company_name})" if name else self.company_name
        return name

    @property
    def tag_list(self):
        return [t.strip() for t in (self.tags or "").split(",") if t.strip()]

    @property
    def primary_address(self):
        parts = [self.address_line1, self.address_line2, ", ".join(filter(None, [self.city, self.state])), self.postal_code]
        return " ".join(part for part in parts if part).strip()


class ClientProperty(db.Model):
    """A service address a client has besides the primary one (a rental, a second building)."""
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False, index=True)
    address_line1 = db.Column(db.String(180), nullable=False, default="")
    address_line2 = db.Column(db.String(180), nullable=False, default="")
    city = db.Column(db.String(100), nullable=False, default="")
    state = db.Column(db.String(40), nullable=False, default="")
    postal_code = db.Column(db.String(20), nullable=False, default="")
    jobber_id = db.Column(db.String(80), nullable=False, default="", index=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)

    @property
    def text(self):
        parts = [self.address_line1, self.address_line2, ", ".join(filter(None, [self.city, self.state])), self.postal_code]
        return " ".join(part for part in parts if part).strip()


class Job(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False, index=True)
    title = db.Column(db.String(180), nullable=False)
    kind = db.Column(db.String(20), nullable=False, default="")             # 1.90.0: '' (not said) · residential · commercial
    description = db.Column(db.Text, nullable=False, default="")
    address_line1 = db.Column(db.String(180), nullable=False, default="")
    address_line2 = db.Column(db.String(180), nullable=False, default="")
    city = db.Column(db.String(100), nullable=False, default="")
    state = db.Column(db.String(40), nullable=False, default="PA")
    postal_code = db.Column(db.String(20), nullable=False, default="")
    status = db.Column(db.String(40), nullable=False, default="new_request", index=True)
    assigned_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    review_at = db.Column(db.DateTime, nullable=True)
    quote_presentation_at = db.Column(db.DateTime, nullable=True)
    work_start_date = db.Column(db.Date, nullable=True)
    work_start_time = db.Column(db.String(5), nullable=False, default="")          # "07:30": when the crew starts (7-8 AM unless the job says otherwise)
    duration_days = db.Column(db.Integer, nullable=False, default=1)
    internal_notes = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    job_number = db.Column(db.Integer, unique=True, nullable=True, index=True)
    contract_amount = db.Column(db.Float, nullable=False, default=0)
    material_cost = db.Column(db.Float, nullable=False, default=0)
    drive_minutes = db.Column(db.Float, nullable=True)
    drive_distance_miles = db.Column(db.Float, nullable=True)
    drive_checked_at = db.Column(db.DateTime, nullable=True)
    drive_error = db.Column(db.String(255), nullable=False, default="")
    drive_minutes_override = db.Column(db.Float, nullable=True)
    source = db.Column(db.String(20), nullable=False, default="")          # '' made here · 'jobber' pulled from Jobber
    jobber_id = db.Column(db.String(80), nullable=False, default="", index=True)
    jobber_number = db.Column(db.String(20), nullable=False, default="")
    jobber_url = db.Column(db.String(255), nullable=False, default="")
    jobber_quote_id = db.Column(db.String(80), nullable=False, default="", index=True)
    jobber_quote_number = db.Column(db.String(20), nullable=False, default="")
    jobber_quote_status = db.Column(db.String(40), nullable=False, default="")
    jobber_quote_total = db.Column(db.Float, nullable=True)
    jobber_request_id = db.Column(db.String(80), nullable=False, default="", index=True)
    jobber_raw = db.Column(db.Text, nullable=False, default="")             # {"job":…, "quote":…, "request":…} as pulled
    jobber_synced_at = db.Column(db.DateTime, nullable=True)
    archived_at = db.Column(db.DateTime, nullable=True, index=True)           # set = on the Archived tab, out of every open list
    archive_reason = db.Column(db.String(400), nullable=False, default="")
    archived_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    assigned_user = db.relationship("User", backref="assigned_jobs", foreign_keys=[assigned_user_id])
    archived_by = db.relationship("User", foreign_keys=[archived_by_user_id])
    quotes = db.relationship("Quote", backref="job", cascade="all, delete-orphan", order_by="Quote.created_at.desc()")
    inspections = db.relationship("OnsiteInspection", backref="job", cascade="all, delete-orphan", order_by="OnsiteInspection.updated_at.desc()")
    material_order = db.relationship("JobMaterialOrder", back_populates="job", uselist=False, cascade="all, delete-orphan")

    @property
    def status_label(self):
        return JOB_STATUS_LABELS.get(self.status, self.status.replace("_", " ").title())

    @property
    def bucket(self):
        """archived · completed · active (quote approved) · quoted (a confirmed quote, no decision yet) · in_works (before a quote)."""
        if self.archived_at:
            return "archived"
        if self.status in {"completed", "declined"}:
            return "completed"
        if self.status in {"approved", "scheduled", "active"}:
            return "active"
        if self.material_order is not None and self.material_order.quote_option_id:
            return "active"
        if any(quote.status == "confirmed" for quote in self.quotes):
            return "quoted"
        if self.jobber_quote_status in ("awaiting_response", "changes_requested"):
            return "quoted"                  # a quote sent from Jobber, waiting on the client
        return "in_works"

    @property
    def jobber(self):
        """What Jobber had for this job (line items, visits, invoices, the quote), for the job page."""
        try:
            return json.loads(self.jobber_raw) if self.jobber_raw else {}
        except ValueError:
            return {}

    @property
    def job_address(self):
        parts = [self.address_line1, self.address_line2, ", ".join(filter(None, [self.city, self.state])), self.postal_code]
        return " ".join(part for part in parts if part).strip()

    @property
    def schedule_anchor(self):
        if self.work_start_date:
            return self.work_start_date
        if self.review_at:
            return self.review_at.date()
        if self.quote_presentation_at:
            return self.quote_presentation_at.date()
        return self.created_at.date()

    @property
    def purchase_order(self):
        last = re.sub(r"[^a-z0-9]", "", self.client.last_name.casefold()) or "client"
        return f"{last}-{self.job_number or self.id}-mat"

    @property
    def labor_cost(self):
        total = 0
        for visit in self.visits:
            rate = visit.hourly_rate or visit.clock_session.user.hourly_rate or 0
            total += (visit.total_seconds / 3600) * rate
        return total

    @property
    def total_material_cost(self):
        receipt_cost = sum(expense.total for expense in self.expenses if expense.category == "Materials direct job")
        return (self.material_cost or 0) + receipt_cost

    @property
    def balance_due(self):
        """What the client owes now: invoices sent and not paid."""
        return round(sum(i.amount for i in self.invoices if i.status == "due"), 2)

    @property
    def balance_left(self):
        """Everything still to be paid under the agreed terms (sent or not yet due)."""
        return round(sum(i.amount for i in self.invoices if i.status in ("due", "pending")), 2)


class OnsiteInspection(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True, index=True)
    findings_json = db.Column(db.Text, nullable=False, default="{}")
    observations = db.Column(db.Text, nullable=False, default="")
    client_priorities = db.Column(db.Text, nullable=False, default="")
    ai_tip = db.Column(db.Text, nullable=False, default="")
    home_age = db.Column(db.String(20), nullable=False, default="unknown")
    top_sellers_json = db.Column(db.Text, nullable=False, default="[]")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    created_by = db.relationship("User")
    photos = db.relationship("OnsiteInspectionPhoto", backref="inspection", cascade="all, delete-orphan", order_by="OnsiteInspectionPhoto.uploaded_at")

    @property
    def findings(self):
        try:
            value = json.loads(self.findings_json or "{}")
            return value if isinstance(value, dict) else {}
        except (TypeError, json.JSONDecodeError):
            return {}

    @property
    def checked_count(self):
        return sum(len(values) for values in self.findings.values() if isinstance(values, list))

    @property
    def top_sellers(self):
        try:
            value = json.loads(self.top_sellers_json or "[]")
            return value if isinstance(value, list) else []
        except (TypeError, json.JSONDecodeError):
            return []


class OnsiteInspectionPhoto(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    inspection_id = db.Column(db.Integer, db.ForeignKey("onsite_inspection.id"), nullable=False, index=True)
    original_name = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)
    caption = db.Column(db.String(255), nullable=False, default="")
    uploaded_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


EXPENSE_CATEGORIES = [
    "Equipment rental", "Van gas", "Van maintenance", "Materials direct job",
    "Materials general overhead", "Hotel", "Small tools general overhead",
    "Meals", "Permits / inspections", "Office supplies", "Marketing",
    "Returns/refund", "COGS subcontractor", "Subscriptions",
]


class Expense(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    submitted_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=False, index=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=True, index=True)
    vendor = db.Column(db.String(180), nullable=False)
    total = db.Column(db.Float, nullable=False, default=0)
    category = db.Column(db.String(100), nullable=False)
    reimbursable = db.Column(db.Boolean, nullable=False, default=False)
    notes = db.Column(db.Text, nullable=False, default="")
    receipt_filename = db.Column(db.String(255), nullable=True)
    expense_date = db.Column(db.Date, nullable=False, default=date.today, index=True)
    jobber_id = db.Column(db.String(80), nullable=False, default="", index=True)    # brought over from a Jobber expense
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    submitted_by = db.relationship("User", backref="expenses")
    job = db.relationship("Job", backref=db.backref("expenses", lazy="selectin"))


class QuickQuote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    client_name = db.Column(db.String(180), nullable=False, default="")
    phone = db.Column(db.String(60), nullable=False, default="")
    email = db.Column(db.String(180), nullable=False, default="")
    address = db.Column(db.String(255), nullable=False, default="")
    description = db.Column(db.Text, nullable=False)
    ai_result_json = db.Column(db.Text, nullable=False, default="")
    ai_message = db.Column(db.Text, nullable=False, default="")
    option_count = db.Column(db.Integer, nullable=False, default=6)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    assigned_job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    created_by = db.relationship("User", foreign_keys=[created_by_user_id])
    assigned_job = db.relationship("Job", foreign_keys=[assigned_job_id])

    @property
    def ai_result(self):
        try: return json.loads(self.ai_result_json) if self.ai_result_json else {}
        except json.JSONDecodeError: return {}


QUOTE_TIERS = ["Economy", "Basic", "Bronze", "Silver", "Gold", "Platinum"]
THREE_OPTION_TIERS = ["Economy", "Silver", "Gold"]


MIN_OPTIONS, MAX_OPTIONS = 1, 10
app.jinja_env.globals["MAX_OPTIONS"] = MAX_OPTIONS
# The tier names for any number of options, lowest to highest (3 and 6 are the ones quotes always had)
TIERS_FOR = {
    1: ["Recommended"],
    2: ["Economy", "Gold"],
    3: THREE_OPTION_TIERS,
    4: ["Economy", "Bronze", "Silver", "Gold"],
    5: ["Economy", "Basic", "Bronze", "Silver", "Gold"],
    6: QUOTE_TIERS,
    7: ["Economy", "Basic", "Bronze", "Silver", "Gold", "Diamond", "Platinum"],
    8: ["Economy", "Basic", "Standard", "Bronze", "Silver", "Gold", "Diamond", "Platinum"],
    9: ["Economy", "Basic", "Standard", "Bronze", "Silver", "Gold", "Premium", "Diamond", "Platinum"],
    10: ["Economy", "Basic", "Standard", "Bronze", "Silver", "Gold", "Premium", "Diamond", "Platinum", "Ultimate"],
}
# 1.64.0 (the user, Dec 9, 2026: "on a quote less than 6 options platinum should never be the top option"): what 2 to 5 options were
OLD_TIERS_FOR = {2: ["Economy", "Platinum"], 3: ["Economy", "Gold", "Platinum"], 4: ["Economy", "Silver", "Gold", "Platinum"],
                 5: ["Economy", "Bronze", "Silver", "Gold", "Platinum"]}


def tier_names_once():
    """Once (Setting tiers_no_platinum_top_once): a draft quote of 2 to 5 options still named as before 1.64.0 (Platinum the top)
    is renamed to the current tiers, by position. Sent quotes and options renamed by hand are never touched."""
    if db.session.get(CompanySetting, "tiers_no_platinum_top_once"):
        return
    for quote in Quote.query.filter(Quote.status == "draft", Quote.option_count.between(2, 5)).all():
        options = sorted(quote.options, key=lambda row: row.position)
        if [o.tier for o in options] == OLD_TIERS_FOR.get(quote.option_count):
            for option, tier in zip(options, quote_tiers(quote.option_count)):
                option.tier = tier
    db.session.add(CompanySetting(key="tiers_no_platinum_top_once", value=datetime.utcnow().isoformat()))
    db.session.commit()


def clean_option_count(value, default=6):
    """A number of options someone typed, kept between MIN_OPTIONS and MAX_OPTIONS (None when it is not a number)."""
    try:
        number = int(float(str(value).strip()))
    except (TypeError, ValueError):
        return default
    return max(MIN_OPTIONS, min(MAX_OPTIONS, number))


def quote_tiers(option_count):
    """The tiers, lowest to highest, for a quote of this many options (1 to 10)."""
    return list(TIERS_FOR[clean_option_count(option_count or 6)])


app.jinja_env.globals["quote_tiers"] = quote_tiers
SERVICE_MARKETS = ("residential", "commercial", "both")


def market_of(quote_or_kind):
    """'residential' or 'commercial' for a quote (its kind) or a kind typed; anything else is residential."""
    kind = getattr(quote_or_kind, "kind", quote_or_kind)
    return "commercial" if kind == "commercial" else "residential"


def services_for(quote_or_kind):
    """1.65.0 (the user, Dec 10, 2026: "if doing a residential quote only can pull residential services and commercial commercial"):
    the Services a residential or commercial quote may use (that market's and those for both)."""
    return Service.query.filter(Service.markets.in_((market_of(quote_or_kind), "both")))


def service_fits(service, quote):
    return service is not None and (service.markets or "both") in (market_of(quote), "both")


OPTION_SORT_MAX = 9990
OPTION_NAME_MAX = 60


def service_options(service):
    """Every option of this Service, its own included, cheapest-level first (option_sort, then id). [service] when it has none."""
    if service is None:
        return []
    if not service.option_group_id:
        return [service]
    rows = Service.query.filter(Service.option_group_id == service.option_group_id).all()
    return sorted(rows, key=lambda s: (s.option_sort or 0, s.id)) or [service]


def option_label(service):
    """How an option is named: its option name, else 'Option <sort>'."""
    return (service.option_name or "").strip() or f"Option {service.option_sort or 10}"


def order_service_options(result, tiers):
    """1.74.0: in Caden's plan, a higher tier never uses a less premium option of a Service than a lower tier used. Walking the tiers from
    the lowest up, a pick below the best option already used in that group becomes that option. Returns what was changed, in words."""
    options = [o for o in result.get("options") or [] if isinstance(o, dict)]
    order = {tier: i for i, tier in enumerate(tiers)}
    options.sort(key=lambda o: order.get(o.get("tier"), len(order)))
    ids = {int(p["service_id"]) for o in options for p in o.get("services") or [] if isinstance(p, dict) and str(p.get("service_id", "")).lstrip("-").isdigit()}
    rows = {s.id: s for s in Service.query.filter(Service.id.in_(ids), Service.option_group_id.isnot(None)).all()} if ids else {}
    best, said = {}, []
    for opt in options:
        for pick in opt.get("services") or []:
            if not isinstance(pick, dict):
                continue
            service = rows.get(pick.get("service_id"))
            if service is None:
                continue
            top = best.get(service.option_group_id)
            if top is not None and (top.option_sort, top.id) > (service.option_sort, service.id) and top.id != service.id:
                said.append(f"{opt.get('tier')}: used {top.name} ({option_label(top)}) instead of {service.name}, so it is at least the option below it.")
                pick["service_id"] = top.id
            elif top is None or (service.option_sort, service.id) > (top.option_sort, top.id):
                best[service.option_group_id] = service
    return said
WARRANTY_LINE = "Lifetime craftsmanship warranty"     # listed under every option for the client; never a cost item
app.jinja_env.globals["WARRANTY_LINE"] = WARRANTY_LINE
app.jinja_env.globals["service_options"] = lambda service: service_options(service)
app.jinja_env.globals["option_label"] = lambda service: option_label(service)
app.jinja_env.globals["is_generator_service"] = lambda service: is_generator_service(service)
app.jinja_env.globals["rows_kw"] = lambda names: rows_kw(names)
app.jinja_env.globals["size_option"] = lambda service, kw: size_option(service, kw)
app.jinja_env.globals["GENERATOR_KW"] = (14, 20, 26)


def describe_ai_error(error):
    """Return a useful, credential-safe explanation for the quoting screen."""
    error_name = error.__class__.__name__
    raw = " ".join(str(error).split())
    raw = re.sub(r"sk-[A-Za-z0-9_-]+", "[API key hidden]", raw)
    explanations = {
        "AuthenticationError": "OpenAI rejected the API key. Verify OPENAI_API_KEY on PythonAnywhere and reload the web app.",
        "RateLimitError": "OpenAI reported a rate or billing limit. Check API billing and usage, then try again.",
        "APIConnectionError": "The server could not connect to OpenAI. Check PythonAnywhere outbound access and try again.",
        "APITimeoutError": "OpenAI did not respond before the request timed out. The existing draft was left unchanged.",
        "BadRequestError": "OpenAI rejected the request format. The server error log contains the technical details.",
        "JSONDecodeError": "Caden returned an incomplete structured response. Try reworking once more; the existing draft was left unchanged.",
    }
    if error_name == "BadRequestError":
        return f"OpenAI refused the request: {_refusal_words(error)}"
    if error_name in explanations:
        return explanations[error_name]
    if isinstance(error, ValueError):
        return f"Caden's option plan did not pass the quote rules: {raw[:320]}"
    return f"{error_name}: {raw[:320]}" if raw else f"Unexpected {error_name}. Check the PythonAnywhere error log for details."


TOP_SELLER_OPPORTUNITIES = [
    "Whole-home surge protection (SPD)",
    "Whole-home electrical safety inspection",
    "Test all GFCI and AFCI protection",
    "Panel inspection and connection torque check",
    "Smoke and carbon-monoxide detector review",
    "Check smoke detectors 10+ years old",
    "Grounding and bonding review",
    "Panel labeling and circuit identification",
]

DEFAULT_CADEN_PROMPT = """Build homeowner proposals from the supplied Power House Service Library and Pricing Sheet Library.

Create exactly the option count and tier order supplied by the application. Every tier costs more than the tier below it
(the first tier the least, the last tier the most); judge it by the total installed cost (materials plus labor), never by the price of one part. A six-option quote uses Economy, Basic, Bronze, Silver, Gold, Platinum. A three-option quote uses Economy, Silver, Gold. Platinum is the top tier only with six or more options.

Every tier must be meaningfully different from the tier immediately below it. As tiers increase, add at least one useful scope item, upgrade product or workmanship quality, improve protection, add convenience, improve appearance, or add longer-term value. Never repeat the same option with only a different title or price. Every option must remain safe and coherent; do not make Basic artificially unsafe or incomplete.

Use polished, plain English that an everyday homeowner understands. Bullets must explain the visible work and client benefit. Avoid unexplained trade jargon. Never invent a warranty, permit promise, code violation, product specification, service, item, ID, or price.

Pricing is deterministic. Prefer a complete Service when one matches because Services may include labor, materials, tools, and scope. Select the exact service ID and a multiplier. Carefully read the example quantity: if a service covers one light bulb and the job needs four, use multiplier 4; if a service covers ten receptacles and the job needs twenty, use multiplier 2.

PRICING REPAIR AND LABOR MEMORY:
For a simple component that does not require a complete service, select an exact Pricing Sheet item ID and quantity. Use per-foot quantities for cable or conduit when appropriate. Pricing Sheet items include material price and may include saved labor hours per unit. Use those values exactly; do not invent either value.

The always-visible pricing repair box may contain several components for one turnkey installation. Match every stated component and quantity. Apply one repair across every option containing the same missing work. When an administrator teaches you labor during quote repair (for example, “a receptacle takes 0.5 hours” or “12/2 takes 0.05 hours per foot”), map that statement to the exact Pricing Sheet item and save it as labor hours per unit. Reuse that stored labor estimate in future quotes. Clearly identify anything that cannot be matched instead of guessing.

Respect explicit pricing-repair mappings stated in the conversation. If no Service or Pricing Sheet item matches, still build every selected option and list the unresolved work under missing services. Do not invent a price.

Use the saved onsite inspection as verified job context. Never claim an unchecked condition was observed. Let the client's stated priorities influence how you explain benefits.

Ask no more than one short follow-up question, and only when one missing fact materially changes safety or the entire scope. Otherwise proceed using clear, conservative assumptions. Never pressure the client toward the most expensive option. Power House values service, safety, honesty, and long-term relationships over maximizing the sale."""

CADEN_LABOR_PROMPT_ADDENDUM = """PRICING REPAIR AND LABOR MEMORY:
The always-visible pricing repair box may contain several components for one turnkey installation. Match every stated component and quantity to exact existing Service or Pricing Sheet IDs. Pricing Sheet items include material price and labor hours per unit. Use per-foot quantities for cable or conduit. Apply one repair across every option containing the same missing work.

When an administrator teaches you labor during quote repair—for example, “a receptacle takes 0.5 hours” or “12/2 takes 0.05 hours per foot”—save it on the exact Pricing Sheet item as labor hours per unit and reuse it in future quotes. Never invent a price, quantity, labor estimate, or catalog match. Clearly identify anything that remains unavailable."""

CADEN_MANUAL_EDIT_ADDENDUM = """MANUAL QUOTE EDITS:
The administrator may directly edit option titles, descriptions, bullet points, quantities, material prices, and labor hours in the live draft. Treat those edits as authoritative. If asked to rework the quote afterward, preserve the stated scope, quantities, pricing mappings, and labor decisions unless the administrator explicitly asks to replace them. Improve organization and homeowner-facing wording without silently undoing manual corrections."""

CADEN_OPTION_STRATEGY_ADDENDUM = """OPTION STRATEGY, INCLUDED LABOR, AND SALES OPPORTUNITIES:
Create exactly the number of options selected in the quote (the office picks 1 to 10) and use only the tier names supplied by the application. The homeowner's original request is not automatically Basic. It may belong in the middle or top option. When safe and sensible, create a less-expensive lower alternative that still solves a real need—for example, replacing sound light bulbs instead of replacing complete fixtures. Never make a lower option unsafe, deceptive, or incomplete for its stated scope.

Normal installation labor, setup, cleanup, and disposal of replaced material are already included in Power House labor pricing. Do not create separate priced lines or client-facing bullets for “labor to perform work,” routine cleanup, ordinary setup, travel, or disposal unless the administrator explicitly identifies an unusual standalone charge. Price work as material quantity plus saved labor hours multiplied by the company labor rate.

Use verified onsite photos, home-age selection, top-seller opportunities, and checklist findings as context. A top-seller selection is an opportunity to consider for an added tier, not proof that the work is required. Never claim an unseen defect or pressure the homeowner.

Manual quote outcome uploads are evidence of where the first AI draft needed correction. Compare those outcomes with the original AI snapshot, learn the documented pattern, and follow administrator-authored knowledge and manual corrections over generic assumptions."""

CADEN_DIRECT_PRICING_ADDENDUM = """DIRECT USER-SUPPLIED PRICING:
An administrator may explicitly supply a material price and labor estimate during quote chat even when the item is absent from Services and the Pricing Sheet. That is authoritative quote input, not missing pricing. Use it immediately as a direct-priced line, include the requested quantity, and produce the complete quote. Never respond that pricing is unavailable after the administrator supplied it.

Only use direct pricing when the exact supporting user message is included as source_message and it states the material price. Never invent or estimate a price. If labor hours are stated, preserve them exactly; otherwise use zero labor hours and clearly retain only the supplied material price. Set create_in_price_sheet true only when the administrator explicitly asks to add, create, or save that item in the Pricing Sheet or catalog. A direct quote price alone must not silently change the central Pricing Sheet."""

CADEN_SHEET_ONLY_ADDENDUM = """PRICES ONLY FROM THE PRICING SHEET:
Every price on a quote comes from the Pricing Sheet (PRICE_LIBRARY, Unconfirmed items included) or a Service (SERVICE_LIBRARY).
Never put a price on a quote yourself and never create a Pricing Sheet item. When an item is not in either library, put it in
missing_services (its name, quantity and unit) and pricing_needed (with your best guess, which is shown only as a hint): it is
listed at the top of the draft, where the office matches it to a Pricing Sheet item. If the office gives you a price in the chat
for something not in the libraries, still list it in missing_services and say they can add it on the Pricing Sheet and match it.
Leave direct_priced_items empty.
QUANTITIES: every line is charged for its quantity, so the quantity is the real count and the name never carries one
("LED wafer light", quantity 12; never "12x LED wafer light", quantity 1). Parts that go with every light or device (bulbs,
trims, housings, brackets, boxes) are that count times how many each takes: 12 fixtures with 2 bulbs each is 24 bulbs."""

CADEN_PRESENTATION_WORDING_V1 = """CLIENT PRESENTATION WORDING:
Every client-facing option bullet must be concise, professional, and easy for a homeowner to understand. Prefer short scope phrases such as “Premium installation of …”, “Premium replacement of …”, “Premium upgrade of …”, or “Professional inspection of …”. Describe what will be completed, not the internal estimating method. Do not write paragraphs, technical explanations, sales hype, or separate bullets for ordinary labor, setup, cleanup, travel, and disposal. Aim for one clear action per bullet and generally 4–12 words."""

CADEN_CLIENT_WORDING_ADDENDUM = """CLIENT WORDING (plain language):
Write for a homeowner, not an electrician. Titles, descriptions, bullets and the introduction must be short and plain.

BULLETS — one bullet is one thing the client gets, 3–10 words, no period, no prices, part numbers, wire sizes or amperage (unless the client asked about them).
Start a bullet with a scope phrase only where it reads naturally:
- "Turnkey installation of …" — a complete new install we supply, wire and finish (an EV charger, a generator hookup, a new circuit, new fixtures).
- "Premium installation of …" — the upgraded product or higher-quality version offered in a higher tier.
- "Replacement of …" or "Premium replacement of …" — swapping something old for something new.
- "Upgrade of …" — improving what is already there (a panel, a service).
- "Safety inspection of …" — checking and testing.
Never force one of these phrases where it reads wrong. Permits, add-ons and protections are named plainly: "Electrical permit and township inspection", "Surge protection for the whole home", "Child-safe receptacles throughout the kitchen".

Name every part by what it does for the homeowner, never by a trade term or acronym:
GFCI receptacle → water-protection receptacle · GFCI breaker → water-protection breaker · AFCI breaker → fire-protection breaker ·
dual-function (AFCI/GFCI) breaker → fire- and water-protection breaker · SPD / surge protective device → whole-home surge protector ·
tamper-resistant receptacle → child-safe receptacle · weather-resistant receptacle with in-use cover → weatherproof outdoor receptacle ·
Romex / NM cable / 12-2 → new wiring · load center / panelboard → electrical panel · meter base / meter socket → electric meter housing ·
service entrance cable (SER/SEU) → main power feed · generator interlock kit → generator safety switch · EV/AC disconnect → outdoor shut-off switch ·
recessed cans / wafers → recessed ceiling lights / slim LED ceiling lights · smoke/CO detectors → smoke and carbon-monoxide alarms ·
ground rods / grounding electrode / bonding → grounding system.
For anything else ask: what would the homeowner call it, and what does it do for them?

Never write bullets for labor, setup, cleanup, travel, disposal, "materials" or testing on its own; they are always included.
When a higher tier upgrades something a lower tier also has, word it to show the upgrade ("Premium installation of designer LED fixtures" above "Turnkey installation of LED fixtures").

TITLES AND TEXT
- Option title: 2–5 words naming the outcome ("Essential outlet repair", "Kitchen safety upgrade", "Complete panel upgrade"). Not the tier name, not a sentence.
- Option description: one sentence under 25 words saying what the homeowner ends up with.
- Introduction: one or two short, friendly sentences. No jargon, no pressure.
- The message to the office: brief; say what you assumed and anything you could not price.

Before you answer, reread every bullet as the homeowner: no acronyms or trade names left, no scope phrase where it reads wrong, no bullet for labor or cleanup, and each higher tier clearly better than the one below."""

ONSITE_CHECKLIST = [
    ("Attic / Crawl Space", [
        "Spare circuits for future expansion", "Service receptacles", "Recessed lighting for future finishing",
        "Entrance-controlled lighting", "Observation camera", "Flood sensors", "Wire management or recessing",
        "Dedicated appliance or equipment circuits", "Rodent-resistant wiring", "Ventilation upgrade", "Whole-home fan upgrade",
    ]),
    ("Basement / Storage / Utility", [
        "Spare circuits for future finishing", "Lighting upgrade", "Consolidated lighting controls", "Additional receptacles",
        "Dedicated circuits for major equipment", "Water or flood sensors", "Additional smoke or carbon-monoxide detection",
        "Main-panel relocation", "Main-panel restoration", "Whole-home surge protection", "Power-factor protection",
        "Service receptacle near equipment", "Battery-backup panel lighting", "Generator interlock or manual transfer equipment",
        "Automatic transfer equipment", "Full service identification", "Load balancing", "Arc-fault protection",
        "Raised receptacle and dehumidifier connection",
    ]),
    ("Bathrooms", [
        "Ventilation upgrade", "Heat lamp or fan", "Shower, ceiling, or vanity lighting", "Additional receptacles",
        "Ventilation motion control", "Dedicated circuit", "Bidet circuit", "Localized GFCI protection", "Heated-floor power",
    ]),
    ("Bedrooms", [
        "Ceiling fan", "Lighting upgrade", "TV wall mount and power", "Cord management", "Bedside receptacles",
        "Lighting switch controls", "Bedside three-way lighting control", "Furniture or bed underglow", "USB charging receptacles",
        "Closet lighting", "Fandelier", "Fixture escutcheons", "Speakers", "Dedicated safe power", "Camera and wall monitor",
        "Exterior-light smart controls",
    ]),
    ("Hallways", [
        "Night-activated pathway receptacles", "Thermostat upgrade", "Attic light-on indicator", "Vacuum or appliance receptacles",
        "Whole-home fan control upgrade", "Hallway lighting upgrade",
    ]),
    ("Home Office", [
        "Electronics surge protection", "Cord management", "Desk-height receptacles", "Dimmable LED task lighting",
        "Ceiling or wall fan", "Dedicated AC or equipment circuit", "Conference or recording lighting", "Speaker system",
        "USB charging receptacles", "Camera system and monitor", "Generator connection", "Computer UPS",
        "Specialty ventilation", "TV mounting", "Dedicated desk-area heat", "Decor underlighting",
    ]),
    ("Kitchen", [
        "Under-cabinet appliance circuits", "Dishwasher or appliance disconnects", "Localized GFCI protection",
        "Ventilation or smoke-removal upgrade", "Smoke-detector relocation", "Recessed or trim lighting upgrade",
        "Chandelier cleaning or service", "Under-cabinet lighting", "Refrigerator outage notification",
        "Countertop USB charging", "Dedicated circuit for overloaded appliances", "Island power", "TV receptacle", "Speaker system",
    ]),
    ("Living Room", [
        "Floor receptacles", "GFCI protection for floor power", "Raised receptacles behind furniture",
        "Entertainment wiring behind TV", "Surge-protected TV receptacle", "Cord management", "Ceiling fan or recessed lighting",
        "Speaker lighting or speaker system", "Replace switched receptacles with lighting controls", "TV mounting", "Accent lighting",
    ]),
]


class Quote(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    status = db.Column(db.String(30), nullable=False, default="draft", index=True)
    revision = db.Column(db.Integer, nullable=False, default=1)
    title = db.Column(db.String(180), nullable=False, default="Service Options")
    introduction = db.Column(db.Text, nullable=False, default="")
    option_count = db.Column(db.Integer, nullable=False, default=6)
    ai_snapshot_json = db.Column(db.Text, nullable=False, default="")
    travel_minutes_snapshot = db.Column(db.Float, nullable=False, default=0)
    travel_cost_snapshot = db.Column(db.Float, nullable=False, default=0)
    travel_origin_snapshot = db.Column(db.String(255), nullable=False, default="")
    travel_destination_snapshot = db.Column(db.String(255), nullable=False, default="")
    travel_method_snapshot = db.Column(db.String(40), nullable=False, default="estimated")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    confirmed_at = db.Column(db.DateTime, nullable=True)
    pricing_needed_json = db.Column(db.Text, nullable=False, default="")    # Caden's suggested prices for unpriced items
    sheet_matches_json = db.Column(db.Text, nullable=False, default="")     # 1.58.4: likely Pricing Sheet matches found for its unpriced items, kept
    web_prices_json = db.Column(db.Text, nullable=False, default="")        # 1.60.0: prices found online for its unpriced items {key: find}
    labor_suggest_json = db.Column(db.Text, nullable=False, default="")     # Mike's suggested labor times: {price_item_id: {hours, reason}}
    scope_json = db.Column(db.Text, nullable=False, default="")             # how Caden worked the job out: {site, assumptions, tiers: [{tier, intent, components}]}
    review_json = db.Column(db.Text, nullable=False, default="")            # Caleb's peer review of the draft: {approved, summary, findings, rounds, fixed}
    tax_rate_snapshot = db.Column(db.Float, nullable=True)                  # the tax % folded into the client's prices, fixed when the quote is confirmed
    observations_json = db.Column(db.Text, nullable=False, default="")      # the proposal's Observations: {found: [...], plan: [...]}
    lighting_json = db.Column(db.Text, nullable=False, default="")          # the room for a lighting layout (lighting.read_room)
    ai_working_since = db.Column(db.DateTime, nullable=True)                # Caden is building in the background since then
    ai_heartbeat = db.Column(db.DateTime, nullable=True)                    # the last time Caden said he is still working (before each AI step)
    ai_run = db.Column(db.String(20), nullable=False, default="")
    kind = db.Column(db.String(20), nullable=False, default="residential")   # residential · commercial (1 option, no fluff)
    exclusions_json = db.Column(db.Text, nullable=False, default="")         # 1.66.0: what the proposal does not include, one line each
    proposal_saved_at = db.Column(db.DateTime, nullable=True)                 # 1.66.0: a person saved the proposal: a rebuild keeps its wording
    setup_confirmed_at = db.Column(db.DateTime, nullable=True)                # 1.85.0: a person confirmed Residential/Commercial and the number of options
    from_quote_id = db.Column(db.Integer, nullable=True)                      # 1.89.0: the version this one was started from (a copy; that one never changes)
    reviewed_at = db.Column(db.DateTime, nullable=True)                       # 1.91.0: a person marked the saved quote reviewed (it is then in Caden's memory)
    reviewed_by_user_id = db.Column(db.Integer, nullable=True)
    scope_of_work = db.Column(db.Text, nullable=False, default="")            # 1.67.0: the proposal's Scope of work, a description ("- " lines are points)
    ai_stage = db.Column(db.String(200), nullable=False, default="")        # what Caden is doing now (the live view)
    rate_key = db.Column(db.String(20), nullable=False, default="standard")   # commercial: which rate on the rate sheet (standard · saturday · emergency · sunday)
    bid_review_json = db.Column(db.Text, nullable=False, default="")          # commercial: Caden's read of the bid documents {summary, watch_out, lines, title, description, bullets}           # the build allowed to write its options; a newer build or a change retires it

    @property
    def exclusions(self):
        """1.66.0: the proposal's Exclusions (what is not included), one line each."""
        try:
            rows = json.loads(self.exclusions_json) if self.exclusions_json else []
        except ValueError:
            rows = []
        return [str(r).strip() for r in rows if str(r).strip()] if isinstance(rows, list) else []

    @property
    def lighting_room(self):
        try:
            value = json.loads(self.lighting_json or "{}")
            return value if isinstance(value, dict) and value.get("length") else None
        except ValueError:
            return None
    created_by = db.relationship("User", backref="created_quotes")
    messages = db.relationship("QuoteMessage", backref="quote", cascade="all, delete-orphan", order_by="QuoteMessage.created_at")
    options = db.relationship("QuoteOption", backref="quote", cascade="all, delete-orphan", order_by="QuoteOption.position")
    manual_outcomes = db.relationship("ManualQuoteUpload", backref="quote", cascade="all, delete-orphan", order_by="ManualQuoteUpload.created_at.desc()")
    documents = db.relationship("QuoteDocument", backref="quote", cascade="all, delete-orphan", order_by="QuoteDocument.created_at")

    @property
    def bid_documents(self):
        return [d for d in self.documents if d.removed_at is None]

    @property
    def bid_review(self):
        try:
            value = json.loads(self.bid_review_json or "{}")
            return value if isinstance(value, dict) and ("watch_out" in value or "lines" in value) else None
        except ValueError:
            return None

    @property
    def labor_rate(self):
        """The hourly rate this quote's labor is priced at: a commercial quote's rate sheet rate, else the company rate."""
        return commercial_rate(self.rate_key) if self.kind == "commercial" else get_labor_rate()

    @property
    def has_missing_pricing(self):
        return any(option.has_missing_price for option in self.options)

    @property
    def tax_rate(self):
        """The tax % in this quote's client prices: fixed when it was confirmed, else today's Setting."""
        return self.tax_rate_snapshot if self.tax_rate_snapshot is not None else quote_tax_rate()

    @property
    def observations(self):
        """{found: [...], plan: [...]} for the proposal's Observations section ({} when none were written)."""
        try:
            value = json.loads(self.observations_json or "{}")
        except ValueError:
            return {}
        if not isinstance(value, dict):
            return {}
        clean = {k: [str(x).strip() for x in value.get(k) or [] if str(x).strip()] for k in ("found", "plan")}
        return clean if clean["found"] or clean["plan"] else {}

    @property
    def review(self):
        try:
            value = json.loads(self.review_json or "{}")
            return value if isinstance(value, dict) and "summary" in value else None
        except ValueError:
            return None

    @property
    def scope(self):
        try:
            value = json.loads(self.scope_json or "{}")
            return value if isinstance(value, dict) and value.get("tiers") else None
        except ValueError:
            return None

    @property
    def labor_suggestions(self):
        try:
            value = json.loads(self.labor_suggest_json or "{}")
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}

    @property
    def pricing_needed(self):
        try:
            value = json.loads(self.pricing_needed_json or "{}")
            return value if isinstance(value, dict) else {}
        except ValueError:
            return {}


class QuoteMessage(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    quote_id = db.Column(db.Integer, db.ForeignKey("quote.id"), nullable=False, index=True)
    role = db.Column(db.String(20), nullable=False)
    content = db.Column(db.Text, nullable=False)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)


# 1.80.0 (the user, Dec 11, 2026: "i want the ability on a quote that i have saved to be able to give "store in memory" button so that our ai can see
# what was described, what was produced, how the final client facing wording looks, etc to help fix future quotes generated"):
# a saved quote kept for Caden as an example. Stored only by a person's press; read by Caden's build (no extra AI call): the few most like the job.
class QuoteMemory(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    quote_id = db.Column(db.Integer, db.ForeignKey("quote.id"), nullable=False, index=True)
    kind = db.Column(db.String(20), nullable=False, default="residential")
    title = db.Column(db.String(200), nullable=False, default="")
    request = db.Column(db.Text, nullable=False, default="")      # what was described
    produced = db.Column(db.Text, nullable=False, default="")     # the options and their lines (never a price)
    wording = db.Column(db.Text, nullable=False, default="")      # what the client reads
    note = db.Column(db.Text, nullable=False, default="")         # the office's words: what to keep or do better
    words = db.Column(db.Text, nullable=False, default="")        # for finding the ones like a new job
    active = db.Column(db.Boolean, nullable=False, default=True)
    stored_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"))
    stored_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    quote = db.relationship("Quote")


class ManualQuoteUpload(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    quote_id = db.Column(db.Integer, db.ForeignKey("quote.id"), nullable=False, index=True)
    uploaded_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    original_name = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)
    extracted_text = db.Column(db.Text, nullable=False, default="")
    notes = db.Column(db.Text, nullable=False, default="")
    ai_snapshot_json = db.Column(db.Text, nullable=False, default="")
    final_snapshot_json = db.Column(db.Text, nullable=False, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    uploaded_by = db.relationship("User")

    @property
    def ai_snapshot(self):
        try: return json.loads(self.ai_snapshot_json) if self.ai_snapshot_json else {}
        except (TypeError, json.JSONDecodeError): return {}

    @property
    def final_snapshot(self):
        try: return json.loads(self.final_snapshot_json) if self.final_snapshot_json else {}
        except (TypeError, json.JSONDecodeError): return {}


class QuoteDocument(db.Model):
    """A bid document on a commercial quote (an RFQ, a scope of work, specs, our own draft): read by Caden for what to look
    out for and the line items to price. Kept under instance/bid-docs (never a public address); removing one only hides it."""
    id = db.Column(db.Integer, primary_key=True)
    quote_id = db.Column(db.Integer, db.ForeignKey("quote.id"), nullable=False, index=True)
    original_name = db.Column(db.String(255), nullable=False)
    stored_name = db.Column(db.String(255), nullable=False)
    extracted_text = db.Column(db.Text, nullable=False, default="")
    uploaded_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    removed_at = db.Column(db.DateTime, nullable=True)


class QuoteOption(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    quote_id = db.Column(db.Integer, db.ForeignKey("quote.id"), nullable=False, index=True)
    tier = db.Column(db.String(30), nullable=False)
    title = db.Column(db.String(180), nullable=False)
    description = db.Column(db.Text, nullable=False, default="")
    bullets_json = db.Column(db.Text, nullable=False, default="[]")
    client_wording_json = db.Column(db.Text, nullable=False, default="")     # 1.88.0: {"sources": ["s:<id>", "i:<id>"], "lines": [...]} put in by apply_client_wording
    position = db.Column(db.Integer, nullable=False, default=0)
    manually_edited = db.Column(db.Boolean, nullable=False, default=False)
    manual_total_override = db.Column(db.Float, nullable=True)
    manual_total_base = db.Column(db.Float, nullable=True)          # 1.63.1: what the lines added up to when that price was typed
    lighting_json = db.Column(db.Text, nullable=False, default="")          # this option's lighting layout (room, fixture, positions)
    # 1.77.0 (the user, Dec 11, 2026: "keep all services even the ones i manually add at the top of the option"): Service lines first
    lines = db.relationship("QuoteOptionService", backref="option", cascade="all, delete-orphan",
                            order_by=lambda: [QuoteOptionService.service_id.is_(None), QuoteOptionService.position])

    @property
    def lighting(self):
        try:
            value = json.loads(self.lighting_json or "{}")
            return value if isinstance(value, dict) and value.get("positions") else None
        except ValueError:
            return None

    @property
    def pictures(self):
        """[(name, static path)] for the materials in this option that have a Pricing Sheet picture, once each."""
        seen, found = set(), []
        for line in self.lines:
            for name, path in line.pictures:
                if path not in seen:
                    seen.add(path); found.append((name, path))
        return found[:12]

    @property
    def client_total(self):
        """What the client sees for this option: its total with the quote's tax folded in (never said as tax)."""
        return round((self.total or 0) * (1 + (self.quote.tax_rate or 0) / 100), 2)

    @property
    def client_pictures(self):
        """The pictures a client sees on the proposal: the Pricing Sheet items' own pictures, never a Service's (its drawing
        or its parts are for the office)."""
        seen, found = set(), []
        for line in self.lines:
            if line.service_id:
                continue
            for name, path in line.pictures:
                if path not in seen:
                    seen.add(path); found.append((name, path))
        return found[:12]

    @property
    def bullets(self):
        try:
            return json.loads(self.bullets_json)
        except (TypeError, json.JSONDecodeError):
            return []

    @property
    def lines_total(self):
        """What the option's lines (and travel) add up to."""
        return sum(line.total for line in self.lines) + (self.quote.travel_cost_snapshot or 0)

    @property
    def price_typed(self):
        """1.63.1: a final price typed on the saved quote holds only while the lines still add up to what they did then;
        change a line (labor, a quantity, a part) and the option's total follows the lines again."""
        if self.manual_total_override is None:
            return False
        return self.manual_total_base is None or abs(self.lines_total - self.manual_total_base) < 0.005

    @property
    def total(self):
        if self.price_typed:
            return self.manual_total_override
        return self.lines_total

    @property
    def material_total(self):
        return sum(line.material_total for line in self.lines)

    @property
    def labor_hours(self):
        travel = (self.quote.travel_minutes_snapshot or 0) / 60 if self.quote.travel_cost_snapshot and self.quote.kind != "commercial" else 0
        return sum(line.labor_hours for line in self.lines) + travel

    @property
    def labor_total(self):
        return sum(line.labor_total for line in self.lines) + (self.quote.travel_cost_snapshot or 0)

    @property
    def has_missing_price(self):
        return any(line.is_missing for line in self.lines)

    @property
    def client_wording(self):
        try:
            value = json.loads(self.client_wording_json or "{}")
        except ValueError:
            value = {}
        value = value if isinstance(value, dict) else {}
        return {"sources": [str(v) for v in value.get("sources") or []], "lines": [str(v) for v in value.get("lines") or []]}

    @property
    def info_rows(self):
        """1.61.0: the information lines of this option's Services (no cost), each once, never one the bullets already say:
        [{"text", "service"}]."""
        said = {canonical_item_name(b) for b in self.bullets}
        found = []
        for line in self.lines:
            for text in line.info_lines:
                key = canonical_item_name(text)
                if key and key not in said:
                    said.add(key); found.append({"text": text, "service": line.service_name})
        return found

    @property
    def info_lines(self):
        return [row["text"] for row in self.info_rows]


class QuoteOptionService(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    option_id = db.Column(db.Integer, db.ForeignKey("quote_option.id"), nullable=False, index=True)
    service_id = db.Column(db.Integer, db.ForeignKey("service.id", ondelete="SET NULL"), nullable=True, index=True)
    price_item_id = db.Column(db.Integer, db.ForeignKey("price_item.id", ondelete="SET NULL"), nullable=True, index=True)
    service_name = db.Column(db.String(180), nullable=False)
    example_quantity = db.Column(db.String(80), nullable=False, default="1")
    multiplier = db.Column(db.Float, nullable=False, default=1)
    unit_price = db.Column(db.Float, nullable=False, default=0)
    material_unit_price = db.Column(db.Float, nullable=True)
    labor_hours_per_unit = db.Column(db.Float, nullable=False, default=0)
    labor_rate_snapshot = db.Column(db.Float, nullable=False, default=0)
    manual_priced = db.Column(db.Boolean, nullable=False, default=False)
    manually_edited = db.Column(db.Boolean, nullable=False, default=False)
    labor_typed_hours = db.Column(db.Float, nullable=True)                     # 1.86.0: a Service line's labor per unit typed on this quote: kept through part changes
    position = db.Column(db.Integer, nullable=False, default=0)
    source_url = db.Column(db.String(400), nullable=False, default="")       # where this line's price came from (Cooper's page, a typed link)
    source_note = db.Column(db.String(255), nullable=False, default="")      # said plainly: "Cooper 1234-56", "Pricing Sheet", a typed note
    source_price = db.Column(db.Float, nullable=True)                         # the price it had there, then
    source_at = db.Column(db.DateTime, nullable=True)                         # when it was taken
    source_item_id = db.Column(db.Integer, nullable=True)                     # the Pricing Sheet item the source was read from
    markup_pct = db.Column(db.Float, nullable=False, default=0)               # 1.61.0: mark-up % on this line's part cost × quantity only, never labor
    service = db.relationship("Service")
    price_item = db.relationship("PriceItem", back_populates="quote_lines")
    parts = db.relationship("QuoteLinePart", cascade="all, delete-orphan", order_by="QuoteLinePart.position", lazy="selectin")

    def same_service(self, other):
        """1.87.0: another line that is this Service (or another option of it)."""
        if not (self.service_id and other.service_id and self.service and other.service):
            return False
        group = self.service.option_group_id
        return other.service_id == self.service_id or bool(group and other.service.option_group_id == group)

    @property
    def other_options_with_service(self):
        """The quote's other options that have this Service (or another option of it) on a line."""
        option = self.option
        if option is None or option.quote is None:
            return []
        return [o for o in option.quote.options if o.id != option.id and any(self.same_service(l) for l in o.lines)]

    @property
    def part_rows(self):
        """A Service line's parts as the draft shows them: this quote's own (when changed), else the Service's."""
        if self.parts:
            return [{"item_id": p.price_item_id, "name": p.name, "qty": p.quantity, "unit": p.unit, "price": p.unit_price, "base": p.base_quantity,
                     "labor": p.labor_hours or 0,
                     "image": p.price_item.image_path if p.price_item and p.price_item.image_path else "", "part": p.price_item.cooper_part_number if p.price_item else ""}
                    for p in self.parts]
        if not (self.service_id and self.service):
            return []
        return [{"item_id": i.catalog_item.id if i.catalog_item else None, "name": i.current_name, "qty": i.quantity or 0, "unit": i.current_unit,
                 "price": i.current_unit_price, "base": i.quantity or 0, "labor": i.current_labor_hours,
                 "image": i.catalog_item.image_path if i.catalog_item and i.catalog_item.image_path else "",
                 "part": i.catalog_item.cooper_part_number if i.catalog_item else ""} for i in self.service.items]

    @property
    def is_missing(self):
        return self.service_id is None and self.price_item_id is None and not self.manual_priced

    @property
    def source_label(self):
        """Where this line's price comes from, said plainly on the draft."""
        if self.service_id:
            return "Service"
        if self.price_item_id:
            return "Pricing Sheet (Unconfirmed)" if self.price_item and self.price_item.category == UNCONFIRMED else "Pricing Sheet"
        if self.manual_priced:
            return "Typed on this quote"
        return "Needs a price"

    @property
    def pictures(self):
        """The Pricing Sheet picture(s) for this line: its item's, or the pictured materials of its Service."""
        if self.price_item_id and self.price_item and self.price_item.image_path:
            return [(self.price_item.name, self.price_item.image_path)]
        if self.service_id and self.service:
            if self.service.drawing_is_picture:                 # a Service shows its own drawing first
                return [(self.service.name, "uploads/services/" + self.service.drawing_filename)]
            return [(row["name"], row["image"]) for row in self.part_rows if row["image"]][:4]
        return []

    @property
    def unconfirmed_item(self):
        return self.price_item if self.price_item_id and self.price_item and self.price_item.category == UNCONFIRMED else None

    @property
    def total(self):
        if self.material_unit_price is None:
            return self.material_total
        return self.material_total + self.labor_total

    @property
    def part_cost(self):
        """The parts at cost: quantity × the part's unit price, before this line's mark-up."""
        unit_material = self.unit_price if self.material_unit_price is None else self.material_unit_price
        return (self.multiplier or 0) * (unit_material or 0)

    @property
    def unit_total(self):
        """What one unit of this line comes to, mark-up included (the draft's "2 × $…")."""
        return self.total / self.multiplier if self.multiplier else (self.unit_price or 0)

    @property
    def markup_amount(self):
        """1.61.0: the line's mark-up, on the part cost × quantity only (labor is never marked up)."""
        return self.part_cost * max(self.markup_pct or 0, 0) / 100

    @property
    def material_total(self):
        return self.part_cost + self.markup_amount

    @property
    def info_lines(self):
        """A Service line's information lines (no cost): what the Service lists for the quote and the client."""
        return self.service.info_lines if self.service_id and self.service else []

    @property
    def labor_hours(self):
        return (self.multiplier or 0) * (self.labor_hours_per_unit or 0)

    @property
    def labor_total(self):
        return self.labor_hours * (self.labor_rate_snapshot or 0)

    @property
    def mike_labor(self):
        """Mike's reason when this line's labor time is the one he filled in on this quote, else ''."""
        item = self.price_item if self.price_item_id else None
        if item is None or not self.labor_hours_per_unit or self.option is None:
            return ""
        said = self.option.quote.labor_suggestions.get(str(item.id)) or {}
        return (said.get("reason") or "Mike's estimate") if said.get("hours") == self.labor_hours_per_unit else ""


class JobAgreement(db.Model):
    """What the client agreed to for a job: the option they chose, extra line items, payment terms and how they approved
    (verbal, or their own consent on the client link). One per job; the link's token is how the client reaches it."""
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, unique=True, index=True)
    quote_option_id = db.Column(db.Integer, db.ForeignKey("quote_option.id", ondelete="SET NULL"), nullable=True)
    terms_key = db.Column(db.String(30), nullable=False, default="50_50")
    milestone = db.Column(db.String(200), nullable=False, default="")          # 33/33/33: "rough-in inspection", …
    approval = db.Column(db.String(20), nullable=False, default="consent")     # verbal · consent
    token = db.Column(db.String(64), nullable=False, unique=True, index=True)
    extras_json = db.Column(db.Text, nullable=False, default="[]")           # [{text, amount}] added to the approval quote
    notes = db.Column(db.Text, nullable=False, default="")                   # shown to the client
    option_total = db.Column(db.Float, nullable=False, default=0)            # the chosen option's client price when saved
    total = db.Column(db.Float, nullable=False, default=0)
    approved_at = db.Column(db.DateTime, nullable=True)
    approved_name = db.Column(db.String(160), nullable=False, default="")
    approved_ip = db.Column(db.String(64), nullable=False, default="")
    link_sent_at = db.Column(db.DateTime, nullable=True)
    link_note = db.Column(db.String(300), nullable=False, default="")         # why the link was not emailed, if it was not
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    job = db.relationship("Job", backref=db.backref("agreement", uselist=False))
    quote_option = db.relationship("QuoteOption")
    invoices = db.relationship("JobInvoice", backref="agreement", order_by="JobInvoice.position")

    @property
    def extras(self):
        try:
            rows = json.loads(self.extras_json or "[]")
        except ValueError:
            return []
        return [r for r in rows if isinstance(r, dict) and str(r.get("text") or "").strip()]

    @property
    def is_approved(self):
        return self.approval == "verbal" or self.approved_at is not None

    @property
    def terms_words(self):
        return billing.terms_label(self.terms_key, self.milestone)

    @property
    def live_invoices(self):
        return [i for i in self.invoices if i.status != "void"]


class JobInvoice(db.Model):
    """One installment of a job's payment terms. pending (not due yet) · due (sent to the client) · paid · void."""
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    agreement_id = db.Column(db.Integer, db.ForeignKey("job_agreement.id"), nullable=False, index=True)
    number = db.Column(db.String(40), nullable=False, default="")
    label = db.Column(db.String(200), nullable=False, default="")
    when = db.Column(db.String(20), nullable=False, default="approval")      # approval · milestone · completion
    when_words = db.Column(db.String(200), nullable=False, default="")
    amount = db.Column(db.Float, nullable=False, default=0)
    position = db.Column(db.Integer, nullable=False, default=0)
    status = db.Column(db.String(20), nullable=False, default="pending", index=True)
    sent_at = db.Column(db.DateTime, nullable=True)
    sent_to = db.Column(db.String(180), nullable=False, default="")
    send_note = db.Column(db.String(300), nullable=False, default="")         # why it was not emailed, if it was not
    check_promised_at = db.Column(db.DateTime, nullable=True)
    stripe_session_id = db.Column(db.String(120), nullable=False, default="")
    paid_at = db.Column(db.DateTime, nullable=True)
    paid_method = db.Column(db.String(20), nullable=False, default="")       # card · check · cash · financing · other
    paid_note = db.Column(db.String(300), nullable=False, default="")
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    due_at = db.Column(db.DateTime, nullable=True)                           # 1.70.0: when it became due (UTC)
    job = db.relationship("Job", backref=db.backref("invoices", order_by="JobInvoice.position"))

    @property
    def due_since(self):
        """When the client was first owed it: the day it became due, else when it was sent, else made."""
        return self.due_at or self.sent_at or self.created_at

    @property
    def days_due(self):
        return max((datetime.utcnow() - self.due_since).days, 0) if self.status == "due" and self.due_since else 0

    @property
    def is_financing(self):
        return self.agreement is not None and self.agreement.terms_key == "finance_6"


class MaintenancePlan(db.Model):
    """1.71.0: a yearly generator maintenance plan on a job (the user's notes, Dec 10, 2026: "Within jobs that will be generator recurring
    yearly payment plans can be setup"). Billed once a year by PlanCharge rows the office makes and sends; never deleted (Stop keeps it)."""
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    level = db.Column(db.String(40), nullable=False, default="")            # Bronze · Silver · Gold · Platinum · Custom
    name = db.Column(db.String(160), nullable=False, default="")
    amount = db.Column(db.Float, nullable=False, default=0)                  # a year
    visits_per_year = db.Column(db.Integer, nullable=False, default=1)
    started_on = db.Column(db.Date, nullable=False)
    next_due = db.Column(db.Date, nullable=False)                           # the start of the next year to bill
    active = db.Column(db.Boolean, nullable=False, default=True)
    stopped_at = db.Column(db.DateTime, nullable=True)
    notes = db.Column(db.String(500), nullable=False, default="")
    created_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    job = db.relationship("Job", backref=db.backref("plans", order_by="MaintenancePlan.created_at"))
    charges = db.relationship("PlanCharge", back_populates="plan", order_by="PlanCharge.period_start")

    def visit_days(self, count=4):
        """The next visit days, spread evenly over the year from the start day."""
        step = 12 // max(self.visits_per_year or 1, 1)
        today = pa_today()
        out, n = [], 0
        while len(out) < count and n < 200:
            day = add_months(self.started_on, step * n)
            if day >= today:
                out.append(day)
            n += 1
        return out


class PlanCharge(db.Model):
    """One year of a maintenance plan: due (made by the office) · paid · void. Emailed only when the office presses Send."""
    id = db.Column(db.Integer, primary_key=True)
    plan_id = db.Column(db.Integer, db.ForeignKey("maintenance_plan.id"), nullable=False, index=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    number = db.Column(db.String(40), nullable=False, default="")
    period_start = db.Column(db.Date, nullable=False)
    period_end = db.Column(db.Date, nullable=False)
    amount = db.Column(db.Float, nullable=False, default=0)
    status = db.Column(db.String(20), nullable=False, default="due", index=True)
    due_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    sent_at = db.Column(db.DateTime, nullable=True)
    sent_to = db.Column(db.String(180), nullable=False, default="")
    paid_at = db.Column(db.DateTime, nullable=True)
    paid_method = db.Column(db.String(20), nullable=False, default="")
    paid_note = db.Column(db.String(300), nullable=False, default="")
    plan = db.relationship("MaintenancePlan", back_populates="charges")
    job = db.relationship("Job")

    @property
    def days_due(self):
        return max((datetime.utcnow() - self.due_at).days, 0) if self.status == "due" else 0


def add_months(day, months):
    """The same day `months` later (the 31st becomes the month's last day)."""
    month = day.month - 1 + months
    year, month = day.year + month // 12, month % 12 + 1
    last = (date(year + month // 12, month % 12 + 1, 1) - timedelta(days=1)).day
    return date(year, month, min(day.day, last))


class PaymentFollowUp(db.Model):
    """1.70.0: one thing the office did to get paid or ask for a review: email · text · call · letter · onsite · review.
    Written only when a person pressed the button; the site never sends anything by itself."""
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, index=True)
    invoice_id = db.Column(db.Integer, db.ForeignKey("job_invoice.id"), nullable=True, index=True)
    kind = db.Column(db.String(20), nullable=False)
    note = db.Column(db.String(500), nullable=False, default="")
    user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    user = db.relationship("User")


class JobMaterialOrder(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    job_id = db.Column(db.Integer, db.ForeignKey("job.id"), nullable=False, unique=True, index=True)
    quote_option_id = db.Column(db.Integer, db.ForeignKey("quote_option.id", ondelete="SET NULL"), nullable=True, index=True)
    selected_by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    status = db.Column(db.String(30), nullable=False, default="draft", index=True)
    selected_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    updated_at = db.Column(db.DateTime, default=datetime.utcnow, onupdate=datetime.utcnow, nullable=False)
    cart_ready_at = db.Column(db.DateTime, nullable=True)
    cart_name = db.Column(db.String(120), nullable=False, default="")         # the Cooper cart it was saved as (Lastname-MAT-JobNumber)
    cart_batch_id = db.Column(db.Integer, nullable=True)                      # the office listener's run that is filling it
    cart_status = db.Column(db.String(30), nullable=False, default="")        # '' · queued · running · saved · partial · not_saved · failed
    cart_message = db.Column(db.String(400), nullable=False, default="")
    update_batch_id = db.Column(db.Integer, nullable=True)                    # the latest "Update from Cooper" for ticked materials
    cart_results_json = db.Column(db.Text, nullable=False, default="")        # [{order_item_id, part_number, name, quantity, status, message}]
    job = db.relationship("Job", back_populates="material_order")

    @property
    def cart_results(self):
        try:
            value = json.loads(self.cart_results_json or "[]")
            return value if isinstance(value, list) else []
        except ValueError:
            return []
    quote_option = db.relationship("QuoteOption")
    selected_by = db.relationship("User")
    items = db.relationship("JobMaterialOrderItem", back_populates="order", cascade="all, delete-orphan", order_by="JobMaterialOrderItem.position")

    @property
    def material_total(self):
        return sum(item.total for item in self.items)


class QuoteLinePart(db.Model):
    """One part of a Service on one quote line, once the parts were changed for this quote (swapped, more or fewer, added).
    The Service itself never changes. quantity is per one of the line (the Service's example quantity); base_quantity is what
    the Service has (0 for a part added here), so the labor follows only what changed."""
    id = db.Column(db.Integer, primary_key=True)
    line_id = db.Column(db.Integer, db.ForeignKey("quote_option_service.id"), nullable=False, index=True)
    position = db.Column(db.Integer, nullable=False, default=0)
    price_item_id = db.Column(db.Integer, db.ForeignKey("price_item.id", ondelete="SET NULL"), nullable=True, index=True)
    name = db.Column(db.String(180), nullable=False)
    unit = db.Column(db.String(40), nullable=False, default="ea")
    quantity = db.Column(db.Float, nullable=False, default=1)
    base_quantity = db.Column(db.Float, nullable=False, default=0)
    unit_price = db.Column(db.Float, nullable=False, default=0)
    labor_hours = db.Column(db.Float, nullable=False, default=0)      # per unit of the part
    price_item = db.relationship("PriceItem")


class JobMaterialOrderItem(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    order_id = db.Column(db.Integer, db.ForeignKey("job_material_order.id"), nullable=False, index=True)
    price_item_id = db.Column(db.Integer, db.ForeignKey("price_item.id", ondelete="SET NULL"), nullable=True, index=True)
    name = db.Column(db.String(180), nullable=False)
    quantity = db.Column(db.Float, nullable=False, default=1)
    unit = db.Column(db.String(40), nullable=False, default="ea")
    unit_price = db.Column(db.Float, nullable=False, default=0)
    supplier = db.Column(db.String(100), nullable=False, default="")
    part_number = db.Column(db.String(120), nullable=False, default="")
    source_services = db.Column(db.Text, nullable=False, default="")
    notes = db.Column(db.String(255), nullable=False, default="")
    position = db.Column(db.Integer, nullable=False, default=0)
    ordered_at = db.Column(db.Date, nullable=True)                       # 1.69.0: when it was ordered (supplier = where)
    order_ref = db.Column(db.String(120), nullable=False, default="")     # the supplier's order number
    eta = db.Column(db.Date, nullable=True)                              # when it is expected
    tracking = db.Column(db.String(300), nullable=False, default="")      # a tracking link or a note
    arrived_at = db.Column(db.DateTime, nullable=True)                   # it is here (UTC)
    order = db.relationship("JobMaterialOrder", back_populates="items")
    price_item = db.relationship("PriceItem")

    @property
    def total(self):
        return (self.quantity or 0) * (self.unit_price or 0)


@login_manager.user_loader
def load_user(user_id):
    return db.session.get(User, int(user_id))


def permission_required(permission):
    def decorator(view):
        @wraps(view)
        @login_required
        def wrapped(*args, **kwargs):
            if not current_user.can(permission):
                abort(403)
            return view(*args, **kwargs)
        return wrapped
    return decorator


@app.context_processor
def inject_access_helpers():
    return {"can": lambda permission: current_user.is_authenticated and current_user.can(permission)}


# ---------------- Lightweight CSRF ----------------
# Small internal team tool with only a couple of users — this is a minimal
# same-origin token check rather than a full CSRF library.

def get_csrf_token():
    if "csrf_token" not in session:
        session["csrf_token"] = secrets.token_hex(16)
    return session["csrf_token"]


def check_csrf():
    token = session.get("csrf_token")
    submitted = request.form.get("csrf_token")
    if not token or not submitted or not secrets.compare_digest(token, submitted):
        abort(400, description="Your session expired — please try again.")


app.jinja_env.globals["csrf_token"] = get_csrf_token


# A page's fetch() asks for JSON. When it gets the login page or an error page instead, the button can only say
# 'Unexpected token "<"'. So a request that asks for JSON is always answered in JSON, with the reason in words.
def wants_json():
    return request.accept_mimetypes.best == "application/json" or request.headers.get("X-Requested-With") == "fetch"


@login_manager.unauthorized_handler
def json_aware_unauthorized():
    if wants_json():
        return jsonify({"error": "You were signed out. Refresh the page, sign in, and try again.", "signed_out": True}), 401
    flash(login_manager.login_message, "message")                 # what Flask-Login does by itself
    return redirect(login_url(login_manager.login_view, request.url))


@app.errorhandler(400)
@app.errorhandler(403)
@app.errorhandler(404)
@app.errorhandler(405)
def json_aware_http_error(error):
    if wants_json():
        message = {400: "This page is out of date (your session expired). Refresh the page and try again.",
                   403: "Your role does not allow this.", 404: "That record no longer exists. Refresh the page.",
                   405: "The site could not take that request. Refresh the page and try again."}[error.code]
        return jsonify({"error": message}), error.code
    return error


@app.errorhandler(500)
def json_aware_server_error(error):
    original = getattr(error, "original_exception", None) or error
    try:
        db.session.rollback()
    except Exception:  # noqa: BLE001
        pass
    entry = record_server_error(original)
    if wants_json():
        return jsonify({"error": "The site hit an error (%s). Try again; if it keeps happening, report it from Bug Reports." % original.__class__.__name__}), 500
    try:
        is_admin = bool(current_user.is_authenticated and current_user.role and current_user.role.is_admin)
    except Exception:  # noqa: BLE001
        is_admin = False
    said = ("<p><b>What went wrong:</b> %s</p><p>It is listed under Settings → Bug Reports → Server errors.</p>"
            % escape(entry["error"])) if is_admin and entry else "<p>It has been recorded for the office.</p>"
    return ("<!doctype html><meta charset='utf-8'><meta name='viewport' content='width=device-width, initial-scale=1'>"
            "<title>Something went wrong — Power House</title><body style='font-family:system-ui,sans-serif;max-width:640px;"
            "margin:12vh auto;padding:0 20px;line-height:1.5;color:#1d1b2e;background:#fff'><h1>Something went wrong</h1>"
            "<p>The site hit an error on this page. Nothing you entered is lost on the server's side, but it may not have been "
            "saved: go back and check before trying again.</p>%s<p><a href='javascript:history.back()'>Go back</a> · "
            "<a href='/'>Home</a></p></body>" % said), 500


SERVER_ERRORS_KEEP = 100


def server_errors_path():
    return os.path.join(basedir, "instance", "server-errors.jsonl")


def record_server_error(exc):
    """Keep what broke (page, person, error, traceback) in instance/server-errors.jsonl, newest last, the last
    SERVER_ERRORS_KEEP. A file, not the database: the error may be the database being busy. Never raises."""
    import traceback
    try:
        try:
            who = current_user.username if current_user.is_authenticated else ""
        except Exception:  # noqa: BLE001
            who = ""
        entry = {"at": datetime.utcnow().isoformat(timespec="seconds"), "method": request.method if has_request_context() else "",
                 "path": request.full_path.rstrip("?")[:300] if has_request_context() else "", "user": who,
                 "error": ("%s: %s" % (exc.__class__.__name__, " ".join(str(exc).split())))[:500],
                 "trace": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))[-12000:]}
        path = server_errors_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
        if os.path.getsize(path) > 2_000_000 or len(open(path, encoding="utf-8").readlines()) > SERVER_ERRORS_KEEP * 2:
            lines = open(path, encoding="utf-8").readlines()[-SERVER_ERRORS_KEEP:]
            with open(path, "w", encoding="utf-8") as handle:
                handle.writelines(lines)
        app.logger.error("Server error on %s %s: %s", entry["method"], entry["path"], entry["error"])
        return entry
    except Exception:  # noqa: BLE001
        return None


# 1.79.1 (the user, Dec 11, 2026: searching and saving on the Pricing Sheet "takes 5 mins ... it should take 2 seconds"): every page that takes
# longer than SLOW_SECONDS is written down (a file, like the server errors: the cause may be the database being busy) with what else this
# server was doing at that moment, and listed on Settings -> Bug Reports -> Slow pages.
SLOW_SECONDS = 2.0
SLOW_KEEP = 200
_IN_FLIGHT = {}
_IN_FLIGHT_LOCK = threading.Lock()


def slow_pages_path():
    return os.path.join(basedir, "instance", "slow-pages.jsonl")


@app.before_request
def _time_request():
    g._started = time.perf_counter()
    g._started_at = datetime.utcnow()
    with _IN_FLIGHT_LOCK:
        _IN_FLIGHT[id(g._get_current_object())] = (request.method + " " + request.full_path.rstrip("?")[:200], time.perf_counter())


@app.teardown_request
def _record_slow_request(exc=None):
    try:
        key = id(g._get_current_object())
        with _IN_FLIGHT_LOCK:
            _IN_FLIGHT.pop(key, None)
            others = [(what, time.perf_counter() - since) for what, since in _IN_FLIGHT.values()]
        started = getattr(g, "_started", None)
        if started is None:
            return
        took = time.perf_counter() - started
        if took < SLOW_SECONDS or request.path.startswith("/static/"):
            return
        try:
            who = current_user.username if current_user.is_authenticated else ""
        except Exception:  # noqa: BLE001
            who = ""
        entry = {"at": g._started_at.isoformat(timespec="seconds"), "method": request.method, "path": request.full_path.rstrip("?")[:300],
                 "seconds": round(took, 1), "user": who, "error": exc.__class__.__name__ if exc else "",
                 "also_running": [{"page": what, "seconds": round(sec, 1)} for what, sec in sorted(others, key=lambda o: -o[1])[:8]]}
        path = slow_pages_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry) + "\n")
        if os.path.getsize(path) > 1_000_000:
            lines = open(path, encoding="utf-8").readlines()[-SLOW_KEEP:]
            with open(path, "w", encoding="utf-8") as handle:
                handle.writelines(lines)
    except Exception:  # noqa: BLE001 — timing a page must never break it
        pass


def slow_pages(limit=50):
    """The newest slow pages first."""
    try:
        with open(slow_pages_path(), encoding="utf-8") as handle:
            lines = handle.readlines()[-limit:]
    except OSError:
        return []
    found = []
    for line in reversed(lines):
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


def server_errors(limit=30):
    """The newest recorded server errors first."""
    try:
        with open(server_errors_path(), encoding="utf-8") as handle:
            lines = handle.readlines()[-limit:]
    except OSError:
        return []
    found = []
    for line in reversed(lines):
        try:
            found.append(json.loads(line))
        except ValueError:
            continue
    return found


# ---------------- Local Cooper updater API ----------------

LOCAL_COOPER_TOKEN_KEY = "local_cooper_updater_token_hash"


def local_cooper_api_required(view):
    @wraps(view)
    def wrapped(*args, **kwargs):
        authorization = request.headers.get("Authorization", "")
        token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
        setting = db.session.get(CompanySetting, LOCAL_COOPER_TOKEN_KEY)
        if not token or setting is None or not check_password_hash(setting.value, token):
            return jsonify({"error": "A valid Local Cooper Updater token is required."}), 401
        return view(*args, **kwargs)
    return wrapped


def normalize_pricing_unit(value):
    normalized = re.sub(r"[^a-z]", "", str(value or "").casefold())
    aliases = {
        "ft": "ft", "foot": "ft", "feet": "ft",
        "ea": "ea", "each": "ea", "piece": "ea", "pieces": "ea", "pc": "ea",
        "box": "box", "roll": "roll", "lb": "lb", "pound": "lb", "job": "job",
    }
    return aliases.get(normalized, normalized)


def calculate_local_cooper_price(price_item, source_price, source_quantity, source_unit):
    try:
        source_price = float(source_price)
        source_quantity = float(source_quantity or 1)
    except (TypeError, ValueError) as exc:
        raise ValueError("Cooper returned an invalid price or package quantity.") from exc
    if source_price < 0 or source_quantity <= 0:
        raise ValueError("Cooper price must be non-negative and package quantity must be greater than zero.")

    requested_unit = normalize_pricing_unit(price_item.unit)
    source_unit = normalize_pricing_unit(source_unit)
    if requested_unit not in {"ft", "ea", "box", "roll", "lb", "job"}:
        raise ValueError(f"Unsupported Pricing Sheet unit '{price_item.unit}'.")
    if not source_unit:
        raise ValueError("Cooper did not identify the source pricing unit.")
    if source_unit != requested_unit:
        raise ValueError(
            f"Unit mismatch: Pricing Sheet uses '{requested_unit}', but Cooper returned '{source_unit}'."
        )

    calculated = source_price / source_quantity
    if source_quantity == 1:
        message = f"Local Cooper scan found ${source_price:,.2f} per {source_unit}."
    else:
        message = (
            f"Local Cooper scan: ${source_price:,.2f} per {source_quantity:,.0f} {source_unit} "
            f"→ ${calculated:,.5f} per {requested_unit}."
        )
    return calculated, message


@app.template_filter("map_price_items")
def map_price_items(items):
    return [{
        "id": item.id,
        "name": item.name,
        "unit": item.unit,
        "price": item.price,
        "labor_hours_per_unit": item.labor_hours_per_unit,
        "cooper_part_number": item.cooper_part_number,
        "supplier_parts": [{"supplier": row.supplier, "part_number": row.part_number} for row in item.supplier_parts],
        "category": item.category,
    } for item in items]


@app.template_filter("map_tools")
def map_tools(items):
    return [{"id": item.id, "name": item.name, "tool_type": item.tool_type, "rental_cost": item.rental_cost, "notes": item.notes} for item in items]


# Client wording: trade terms become what the part does for the homeowner. Applied to everything a client reads,
# whatever wrote it (Caden, a manual edit, an older quote). Order matters: the most specific phrases first.
CLIENT_TERMS = [
    (r"\b(?:dual[- ]function|AFCI\s*/\s*GFCI|GFCI\s*/\s*AFCI|combination AFCI/GFCI)\s+breakers?\b", "fire- and water-protection breaker", True),
    (r"\b(?:GFCI|GFI|ground[- ]fault(?: circuit interrupter)?)\s+breakers?\b", "water-protection breaker", True),
    (r"\b(?:AFCI|arc[- ]fault(?: circuit interrupter)?)\s+breakers?\b", "fire-protection breaker", True),
    (r"\b(?:GFCI|GFI|ground[- ]fault(?: circuit interrupter)?)\s+(?:receptacles?|outlets?|plugs?|devices?)\b", "water-protection receptacle", True),
    (r"\b(?:GFCI|GFI|ground[- ]fault)\s+protect(?:ion|ed)\b", "water protection", False),
    (r"\b(?:AFCI|arc[- ]fault)\s+protect(?:ion|ed)\b", "fire protection", False),
    (r"\b(?:GFCI|GFI)s?\b", "water-protection receptacle", True),
    (r"\b(?:AFCI)s?\b", "fire-protection breaker", True),
    (r"\b(?:whole[- ](?:home|house)\s+)?(?:surge protective devices?|SPDs?|type\s*[12]\s+surge (?:protectors?|devices?))\b", "whole-home surge protector", True),
    (r"\b(?:TR|tamper[- ]resistant)\s+(?:receptacles?|outlets?)\b", "child-safe receptacle", True),
    (r"\b(?:WR|weather[- ]resistant)\s+(?:receptacles?|outlets?)(?:\s+with\s+(?:an?\s+)?(?:in[- ]use|bubble)\s+covers?)?\b", "weatherproof outdoor receptacle", True),
    (r"\b(?:in[- ]use|bubble)\s+covers?\b", "weatherproof cover", True),
    (r"\b\d{1,2}\s*[/-]\s*\d\s*(?:w/?\s*g(?:round)?\s*)?(?:romex|nm-?b?|nm cable|cable|wire)\b", "new wiring", False),
    (r"\b(?:romex|nm-?b cable|nm cable)\b", "wiring", False),
    (r"\b(?:load\s*cent(?:er|re)s?|panelboards?|breaker box(?:es)?)\b", "electrical panel", True),
    (r"\bmeter (?:base|socket|can)s?\b", "electric meter housing", True),
    (r"\b(?:service entrance cable|SER cable|SEU cable|SER|SEU)\b", "main power feed", False),
    (r"\b(?:generator\s+)?interlock(?:\s+kit)?s?\b", "generator safety switch", True),
    (r"\b(?:EV|AC|A/C|fused|non[- ]fused|outdoor)\s+disconnects?\b", "outdoor shut-off switch", True),
    (r"\brecessed cans?\b|\bcan lights?\b", "recessed ceiling lights", False),
    (r"\b(?:LED\s+)?wafer lights?\b|\bwafers\b", "slim LED ceiling lights", False),
    (r"\bsmoke/CO detectors?\b|\bsmoke and CO detectors?\b", "smoke and carbon-monoxide alarms", False),
    (r"\bCO detectors?\b", "carbon-monoxide alarm", True),
    (r"\bsmoke detectors?\b", "smoke alarm", True),
    (r"\b(?:ground(?:ing)? rods?|grounding electrodes?(?: system)?)\b", "grounding system", False),
    (r"\bEMT\b", "metal conduit", False),
]
_CLIENT_TERMS = [(re.compile(pattern, re.IGNORECASE), words, plural) for pattern, words, plural in CLIENT_TERMS]


def plain_terms(text):
    """Replace trade terms with plain words. Keeps plurals plural ("GFCI outlets" → "water-protection receptacles")."""
    text = str(text or "")
    for pattern, words, can_be_plural in _CLIENT_TERMS:
        def swap(match, words=words, can_be_plural=can_be_plural):
            found = match.group(0)
            plural = can_be_plural and re.search(r"(?:s|es)$", found.split()[-1], re.IGNORECASE) and not found.lower().endswith(("ss", "us"))
            result = words + ("s" if plural and not words.endswith("s") else "")
            return result[0].upper() + result[1:] if found[:1].isupper() and match.start() == 0 else result
        text = pattern.sub(swap, text)
    text = re.sub(r"\b(new )new\b", r"\1", text, flags=re.IGNORECASE)
    return re.sub(r"\s{2,}", " ", text).strip()


SCOPE_VERBS = (
    (r"^(?:install(?:ation)?(?:\s+of)?|installing)\s+", "Turnkey installation of "),
    (r"^(?:replace(?:ment)?(?:\s+of)?|replacing|swap(?:\s+out)?)\s+", "Replacement of "),
    (r"^(?:upgrade(?:\s+of)?|upgrading)\s+", "Upgrade of "),
    (r"^(?:inspect(?:ion)?(?:\s+of)?|check(?:ing)?|test(?:ing)?)\s+", "Safety inspection of "),
    (r"^(?:provide|supply|furnish|add|run|wire)\s+", "Turnkey installation of "),
)


LEAD_VERB_PAIR = re.compile(r"^(?:supply|provide|furnish|add|run|wire|install|mount|hang)(?:\s*(?:,|and|&|\+)\s*(?:supply|provide|furnish|add|run|wire|"
                            r"install|mount|hang|connect))+\s+(?=\S)", re.IGNORECASE)
NOT_A_NOUN_START = re.compile(r"^(?:and|or|to|with|for|in|on|at|by|install|installing|replace|replacing|wire|wiring|run|add|mount|hang|"
                              r"connect|upgrade|inspect|test|check|provide|supply)\b", re.IGNORECASE)
BROKEN_WORDING = re.compile(r"\b(?:of|for|and|the|a|an|to|with)\s+(?:and|or|of|to|with)\b|\b(\w{3,})\s+\1\b|"
                            r"\b(?:installation|replacement|upgrade|inspection) of [^,]*\b(?:install|replace|upgrade|inspect)\b", re.IGNORECASE)


def wording_problem(text):
    """Why a client-facing line reads wrong ("Turnkey installation of and install lights"), or ''."""
    text = str(text or "")
    found = BROKEN_WORDING.search(text)
    if found:
        return f'"{found.group(0)}" does not read right'
    return ""


def professionalize_scope_bullet(value):
    """A short, plain, homeowner-facing scope line. A bullet that starts with an action ("Install …", "Replace …")
    becomes a scope phrase ("Turnkey installation of …", "Replacement of …"); Caden chooses "Premium …" himself for
    an upgraded product. Anything else (a permit, a protection, an add-on) is
    left as it is. Trade terms become plain words."""
    scope = re.sub(r"\s+", " ", str(value or "")).strip(" \t\r\n-•.;:")
    if not scope:
        return ""
    scope = re.sub(r"^(?:we\s+will|we'll|our\s+team\s+will|power\s*house\s+will)\s+", "", scope, flags=re.IGNORECASE)
    scope = re.split(r"[;]|(?<=[.!?])\s+", scope, maxsplit=1)[0].strip(" .")
    scope = LEAD_VERB_PAIR.sub("Install ", scope)               # "Add and install new lights" -> "Install new lights"
    original = scope
    if not re.match(r"^(?:premium|turnkey|professional|safety|replacement\s+of|upgrade\s+of)\b", scope, flags=re.IGNORECASE):
        for pattern, prefix in SCOPE_VERBS:
            if re.match(pattern, scope, flags=re.IGNORECASE):
                rest = re.sub(pattern, "", scope, count=1, flags=re.IGNORECASE).strip()
                if rest and not NOT_A_NOUN_START.match(rest):       # only where it reads: never "installation of and …"
                    scope = prefix + rest
                break
    if wording_problem(scope) and not wording_problem(original):
        scope = original
    scope = re.sub(r"\b(installation|replacement|upgrade|inspection) of (?:and|or|&) (?:install|wire|add|replace|run|mount|hang|upgrade|inspect)(?:ing)?\s+",
                   r"\1 of ", scope, flags=re.IGNORECASE)                # an older saved line: "installation of and install lights"
    scope = re.sub(r"\b(\w{3,})\s+\1\b", r"\1", scope, flags=re.IGNORECASE)   # "kitchen kitchen"
    result = plain_terms(scope)
    result = re.sub(r"\b(installation|replacement|upgrade|inspection) of (?:the |a |an )?new\b", r"\1 of new", result, flags=re.IGNORECASE)
    result = result[:1].upper() + result[1:]
    if len(result) > 125:
        shortened = result[:125].rsplit(" ", 1)[0].rstrip(" ,.-")
        result = shortened if shortened else result[:125]
    return result.rstrip(" .")


app.jinja_env.filters["presentation_scope"] = professionalize_scope_bullet
app.jinja_env.filters["plain_terms"] = plain_terms


def _from_json(text):
    try:
        return json.loads(text or "[]")
    except ValueError:
        return []


app.jinja_env.filters["fromjson"] = _from_json


# ---------------- Setup gate ----------------
# If there are no users yet, every request is routed to /setup to create
# the first account instead of showing a login form nobody can use.

@app.before_request
def require_setup_if_no_users():
    if request.endpoint in ("setup", "static"):
        return
    if User.query.count() == 0:
        return redirect(url_for("setup"))


@app.before_request
def enforce_role_permissions():
    if not current_user.is_authenticated or request.endpoint in {"static", "logout", "dashboard"}:
        return
    admin_endpoints = {"settings", "billing_google_keys", "billing_google_callback", "billing_google_disconnect", "billing_test_email",
                       "billing_stripe_keys", "billing_stripe_remove", "billing_details", "save_commercial_rates", "update_routing_settings", "update_quote_model", "update_quote_tax", "settings_bug_reports", "create_bug_report", "update_bug_report", "tools_library", "create_tool", "edit_tool", "delete_tool", "generate_local_cooper_token", "revoke_local_cooper_token", "roles", "update_role", "create_agent", "edit_agent", "add_agent_knowledge", "edit_agent_knowledge", "delete_agent_knowledge", "upload_agent_file", "delete_agent_file", "add_user", "update_user", "reset_password", "delete_user", "releases_page", "releases_status", "releases_connect", "releases_disconnect", "releases_check", "releases_deploy", "releases_restore", "releases_auto", "jobber_page", "jobber_keys", "jobber_connect", "jobber_callback", "jobber_disconnect", "jobber_pull", "jobber_status", "jobber_import", "jobber_people_save", "jobber_schedule_import", "jobber_update", "jobber_expenses_import", "jobber_auto_save", "jobber_send_client", "jobber_keep_here", "quickbooks_page", "quickbooks_keys", "quickbooks_callback", "quickbooks_disconnect", "quickbooks_read",
                       "job_analytics", "cooper_account", "test_cooper_account", "check_cooper_prices", "cancel_cooper_price_sync", "cooper_sync_preview",
                       "apply_cooper_prices", "start_cooper_catalog", "unconfirmed_switch", "update_job_materials_from_cooper",
                       "labor_calculator", "upload_labor_reference", "apply_labor_proposals", "ask_mike", "update_labor_rate", "download_cooper_listener"}
    if request.endpoint in admin_endpoints and not (current_user.role and current_user.role.is_admin):
        abort(403)
    permission_by_endpoint = {
        "pricing_sheet":"view_pricing", "labor_calculator":"view_pricing", "upload_labor_reference":"view_pricing", "apply_labor_proposals":"view_pricing", "ask_mike":"view_pricing", "check_cooper_prices":"view_pricing", "cancel_cooper_price_sync":"view_pricing", "cooper_sync_status":"view_pricing", "cooper_sync_preview":"view_pricing", "apply_cooper_prices":"view_pricing", "update_labor_rate":"view_pricing", "create_price_item":"view_pricing", "kohler_upload":"view_pricing", "kohler_review":"view_pricing", "kohler_apply":"view_pricing", "paste_list":"view_pricing", "paste_review":"view_pricing", "paste_apply":"view_pricing", "edit_price_item":"view_pricing", "delete_price_item":"view_pricing", "cleanup_duplicate_price_items":"view_pricing", "upload_price_item_image":"view_pricing", "remove_selected_price_items":"view_pricing", "start_cooper_catalog":"view_pricing", "unconfirmed_switch":"view_pricing", "move_selected_price_items":"view_pricing", "price_item_profile":"view_pricing",
        "services":"view_services", "create_service":"view_services", "service_detail":"view_services", "save_drawing_spots":"view_services", "start_service_render":"view_services", "service_render_status":"view_services", "service_order_checklist":"view_services", "edit_service":"view_services", "delete_service":"view_services", "duplicate_service":"view_services", "new_service_option":"view_services", "leave_service_options":"view_services", "swap_line_option":"view_quoting", "resize_line_generator":"view_quoting", "make_generator_size":"view_services",
        "generate_quote":"view_quoting", "store_quote_memory":"view_quoting", "mark_quote_reviewed":"view_quoting", "unmark_quote_reviewed":"view_quoting", "set_presentation_day":"view_quoting", "recent_quotes":"view_quoting", "forget_quote_memory":"view_quoting", "quote_assistant":"view_quoting", "caden_status":"view_quoting", "caden_stop":"view_quoting", "quote_presentation":"view_quoting", "reopen_quote":"view_quoting", "residential_plans_save":"view_jobs", "new_quote_version":"view_quoting", "use_lines_price":"view_quoting", "write_quote_proposal":"view_quoting", "save_quote_proposal":"view_quoting", "edit_saved_quote":"view_quoting", "beautify_quote_lines":"view_quoting", "draft_quote_observations":"view_quoting", "create_quick_quote":"view_quoting", "assign_quick_quote":"view_quoting", "set_quote_option_count":"view_quoting", "set_quote_kind":"view_quoting", "confirm_quote_setup":"view_quoting", "set_quote_rate":"view_quoting", "upload_bid_documents":"view_quoting", "bid_document_file":"view_quoting", "remove_bid_document":"view_quoting", "read_bid_documents":"view_quoting", "use_bid_review":"view_quoting", "find_cooper_prices":"view_quoting", "upload_manual_quote_outcome":"view_quoting", "manual_quote_file":"view_quoting", "repair_quote_missing":"view_quoting", "ai_repair_quote_pricing":"view_quoting", "edit_quote_option":"view_quoting", "remove_draft_option":"view_quoting", "rework_quote":"view_quoting", "use_quote_prices":"view_quoting", "start_quote_over":"view_quoting", "use_sheet_item":"view_quoting", "suggest_quote_labor":"view_quoting", "save_item_labor":"view_quoting", "quote_price_order":"view_quoting", "save_line_parts":"view_quoting", "remove_part_everywhere":"view_quoting", "save_line_quantity":"view_quoting", "add_service_to_option":"view_quoting", "type_missing_item":"view_quoting", "confirm_unconfirmed_item":"view_pricing",
        "clients":"view_clients", "create_client":"view_clients", "client_detail":"view_clients", "edit_client":"view_clients", "delete_client":"view_clients",
        "jobs":"view_jobs", "pipeline_page":"view_jobs", "pipeline_jobs":"view_jobs", "pipeline_move":"view_jobs", "quote_return_day":"view_time", "job_schedule_options":"view_jobs", "create_job":"view_jobs", "client_lookup":"view_jobs", "take_call":"view_jobs", "schedule_jobs":"view_schedule", "schedule_assign":"view_schedule", "remove_schedule_visit":"view_schedule", "call_distance":"view_jobs", "job_detail":"view_jobs", "edit_job":"view_jobs", "archive_job":"view_jobs", "unarchive_job":"view_jobs", "save_job_terms":"view_jobs", "send_job_invoice":"view_jobs", "send_approval_link":"view_jobs", "payments":"view_jobs", "payments_settings":"view_jobs", "payment_reminder":"view_jobs", "payment_log":"view_jobs", "payment_letter":"view_jobs", "review_request":"view_jobs", "collected_on_site":"view_time", "save_plan":"view_jobs", "stop_plan":"view_jobs", "plan_charge_make":"view_jobs", "plan_charge_send":"view_jobs", "plan_charge_paid":"view_jobs", "save_material_deliveries":"view_jobs", "materials_waiting":"view_jobs", "record_invoice_paid":"view_jobs", "delete_job":"view_jobs", "select_job_quote_option":"view_jobs", "job_material_order":"view_jobs", "update_job_material_order":"view_jobs", "add_job_material_order_item":"view_jobs", "add_job_material_order_to_cart":"view_jobs", "remove_job_material_order_item":"view_jobs", "suggest_job_materials":"view_jobs", "update_job_materials_from_cooper":"view_jobs", "add_job_note":"view_jobs", "remove_job_note":"view_jobs", "job_note_photo":"view_jobs", "set_job_material_order_quantity":"view_jobs", "schedule":"view_schedule",
        "time_tracking":"view_time", "clock_in":"view_time", "clock_out":"view_time", "start_job_visit":"view_time", "stop_job_visit":"view_time", "timesheet":"view_time", "tasks":"view_tasks", "create_task":"view_tasks", "update_task_status":"view_tasks", "ask_brendon":"view_tasks", "trainings":"view_training", "create_training":"view_training", "edit_training":"view_training", "training_detail":"view_training",
        "finance_dashboard":"view_finance", "expenses":"view_expenses", "create_expense":"view_expenses", "expense_receipt":"view_expenses",
        "onsite_checklist":"view_sales", "onsite_checklist_job":"view_sales", "save_onsite_checklist":"view_sales", "refresh_inspection_tip":"view_sales", "inspection_photo":"view_sales", "delete_inspection_photo":"view_sales", "sales_reviews":"view_sales",
    }
    permission = permission_by_endpoint.get(request.endpoint)
    if permission and not current_user.can(permission):
        abort(403)


# ---------------- Routes ----------------

@app.route("/setup", methods=["GET", "POST"])
def setup():
    if User.query.count() > 0:
        return redirect(url_for("login"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        confirm = request.form.get("confirm", "")

        error = validate_new_account(username, password, confirm)
        if error:
            flash(error, "error")
            return render_template("setup.html", username=username)

        admin_role = Role.query.filter_by(name="Admin").first()
        user = User(username=username, role=admin_role)
        user.set_password(password)
        db.session.add(user)
        db.session.commit()
        login_user(user)
        flash("Account created. Welcome to Power House Electrical Solutions.", "success")
        return redirect(url_for("dashboard"))

    return render_template("setup.html", username="")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("dashboard"))

    if request.method == "POST":
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        user = User.query.filter_by(username=username).first()

        if user and user.check_password(password):
            login_user(user)
            next_url = request.args.get("next")
            return redirect(next_url or url_for("dashboard"))

        flash("Incorrect username or password.", "error")
        return render_template("login.html", username=username)

    return render_template("login.html", username="")


@app.route("/account/theme", methods=["POST"])
@login_required
def set_theme():
    """Your name -> Modern or Dark: kept on your account, so every page and device shows the look you picked."""
    check_csrf()
    look = request.form.get("theme", "")
    current_user.theme = "dark" if look == "dark" else ""
    db.session.commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"ok": True, "theme": current_user.look})
    back = request.form.get("next", "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("dashboard"))


@app.route("/logout")
@login_required
def logout():
    logout_user()
    flash("Logged out.", "success")
    return redirect(url_for("login"))


@app.route("/")
@login_required
def dashboard():
    quotes = dashboard_quotes() if current_user.can("view_quoting") else None
    return render_template("dashboard.html", service_count=Service.query.count(), quotes=quotes,
                           todays_jobs=dashboard_schedule(skip_presentations=quotes is not None), all_schedules=current_user.can("view_all_schedules"))


def dashboard_schedule(day=None, skip_presentations=False):
    """1.92.0 (the user, Dec 14, 2026: "jobs scheduled that day should be on dashboard as well"): every open job on today's schedule
    (Pennsylvania), once each, earliest first, with what it is on for: [{"job", "time", "what": [...]}]. Whoever sees every schedule
    sees everybody's day, anyone else only theirs (the schedule's own rule). A quote presentation already has its own card above when
    the person sees quotes, so it is left out here then."""
    day = day or pa_today()
    rows = {}
    for event in schedule_events(day, day, None if current_user.can("view_all_schedules") else current_user).get(day, []):
        job = event["job"]
        if job.status in ("completed", "declined") or job.archived_at or (skip_presentations and event["type"] == "quote"):
            continue
        row = rows.setdefault(job.id, {"job": job, "time": event["time"].split(" · ")[0], "what": []})
        if event["label"] not in row["what"]:
            row["what"].append(event["label"])
        if not row["time"]:
            row["time"] = event["time"].split(" · ")[0]
    return list(rows.values())


@app.route("/quoting/services")
@login_required
def services():
    search = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    market = request.args.get("market", "")
    market = market if market in ("residential", "commercial") else ""
    query = services_for(market) if market else Service.query
    if search:
        query = query.filter(db.or_(Service.name.ilike(f"%{search}%"), Service.description.ilike(f"%{search}%")))
    if category:
        query = query.filter_by(category=category)
    service_list = library_cards(query.order_by(Service.category, Service.name).all())
    categories = [row[0] for row in db.session.query(Service.category).distinct().order_by(Service.category).all()]
    return render_template("services.html", services=service_list, categories=categories, search=search, selected_category=category, market=market)


def library_cards(rows):
    """1.79.0 (the user, Dec 11, 2026: "if a service has 2 options on it dont show it as 2 services - its one service ... the options are
    visible once youre inside the service"): the library lists a Service with options once. The card opens the group's first Service when
    it is listed, else its least premium listed option, and carries `card_name` (the group's name) and `card_options` (how many options)."""
    groups = {}
    for row in rows:
        if row.option_group_id:
            groups.setdefault(row.option_group_id, []).append(row)
    counts, names = {}, {}
    if groups:
        for gid, n in db.session.query(Service.option_group_id, db.func.count(Service.id)).filter(Service.option_group_id.in_(groups)).group_by(Service.option_group_id):
            counts[gid] = n
        names = dict(db.session.query(Service.id, Service.name).filter(Service.id.in_(groups)).all())
    shown, out = set(), []
    for row in rows:
        gid = row.option_group_id
        if not gid:
            row.card_name, row.card_options = row.name, 0
            out.append(row); continue
        if gid in shown:
            continue
        shown.add(gid)
        members = groups[gid]
        pick = next((m for m in members if m.id == gid), None) or min(members, key=lambda m: (m.option_sort or 0, m.id))
        pick.card_name = names.get(gid) or pick.name
        pick.card_options = counts.get(gid, len(members))
        out.append(pick)
    return out


def _price_supplier_key():
    return (db.select(db.func.min(db.func.lower(SupplierPartNumber.supplier))).where(SupplierPartNumber.price_item_id == PriceItem.id)
            .correlate(PriceItem).scalar_subquery())


def _price_usage_key():
    return (db.select(db.func.count(ServiceItemPricingLink.id)).where(ServiceItemPricingLink.price_item_id == PriceItem.id)
            .correlate(PriceItem).scalar_subquery())


# 1.79.1: the Pricing Sheet's sorts, done by the database (each a list of columns, then the name)
PRICING_SORTS = {
    "name": lambda: [db.func.lower(PriceItem.name)],
    "category": lambda: [db.func.lower(PriceItem.category), db.func.lower(PriceItem.name)],
    "supplier": lambda: [db.func.coalesce(_price_supplier_key(), ""), db.func.lower(PriceItem.name)],
    "unit": lambda: [PriceItem.unit, db.func.lower(PriceItem.name)],
    "price": lambda: [PriceItem.price, db.func.lower(PriceItem.name)],
    "labor": lambda: [PriceItem.labor_hours_per_unit, db.func.lower(PriceItem.name)],
    "usage": lambda: [_price_usage_key(), db.func.lower(PriceItem.name)],
}


@app.route("/quoting/pricing")
@login_required
def pricing_sheet():
    search = request.args.get("q", "").strip()
    category = request.args.get("category", "").strip()
    supplier = request.args.get("supplier", "").strip()
    unit = request.args.get("unit", "").strip()
    sort = request.args.get("sort", "name")
    direction = request.args.get("direction", "asc")
    review_duplicates = request.args.get("duplicates") == "1"
    # 1.93.0 (the user, Dec 14, 2026: "searching something on the pricing sheet takes hours to load ... it should be INSTANT"): every
    # count, filter and sort here reads only the slim covering index ix_price_item_find (name, part number, category, unit, price, labor)
    # and the supplier numbers' own index, never the Pricing Sheet's rows, which carry Cooper's whole spec sheet (about 1 GB on the live
    # sheet: every search read it several times). Only the page's 50 rows are read in full, by id. Never filter or sort this page on a
    # column outside that index, and never select whole rows before the page is cut.
    query = db.session.query(PriceItem.id).filter(PriceItem.active.is_(True))
    if search:
        for word in search.split()[:8]:
            like = f"%{word}%"
            numbers = db.session.query(SupplierPartNumber.price_item_id).filter(
                db.or_(SupplierPartNumber.supplier.ilike(like), SupplierPartNumber.part_number.ilike(like)))
            query = query.filter(db.or_(PriceItem.name.ilike(like), PriceItem.cooper_part_number.ilike(like), PriceItem.id.in_(numbers)))
    if category:
        query = query.filter(PriceItem.category == category)
    if supplier:
        query = query.filter(PriceItem.id.in_(db.session.query(SupplierPartNumber.price_item_id).filter(SupplierPartNumber.supplier == supplier)))
    if unit:
        query = query.filter(PriceItem.unit == unit)
    unconfirmed_count = db.session.query(db.func.count(PriceItem.id)).filter(PriceItem.active.is_(True), PriceItem.category == UNCONFIRMED).scalar()
    if category != UNCONFIRMED and not search:
        query = query.filter(PriceItem.category != UNCONFIRMED)       # thousands of catalog items stay out of the way
    sort = sort if sort in PRICING_SORTS else "name"
    direction = direction if direction in {"asc", "desc"} else "asc"
    categories = [row[0] for row in db.session.query(PriceItem.category).filter(PriceItem.active.is_(True)).distinct().order_by(PriceItem.category).all()]
    suppliers = [row[0] for row in db.session.query(SupplierPartNumber.supplier).filter(
        SupplierPartNumber.price_item_id.in_(db.session.query(PriceItem.id).filter(PriceItem.active.is_(True)))).distinct().order_by(SupplierPartNumber.supplier).all()]
    active_sync = PriceSyncRun.query.filter(PriceSyncRun.status.in_(("queued", "running"))).order_by(PriceSyncRun.updated_at.desc()).first()
    latest_sync = PriceSyncRun.query.filter_by(status="complete").order_by(PriceSyncRun.updated_at.desc()).first()
    if review_duplicates:                     # the duplicate review compares every item with every other: it needs them all
        items = PriceItem.query.filter(PriceItem.id.in_(query)).options(db.defer(PriceItem.specs_json)).all()
        items.sort(key=lambda item: canonical_item_name(item.name), reverse=direction == "desc")
        duplicate_pairs = find_near_duplicate_price_items(items)
        total_items = len(items)
    else:
        duplicate_pairs = []
        total_items = db.session.query(db.func.count()).select_from(query.order_by(None).subquery()).scalar()
    page_count = max(1, -(-total_items // PRICING_PAGE_SIZE))
    page = min(max(request.args.get("page", 1, type=int) or 1, 1), page_count)
    if review_duplicates:
        items = items[(page - 1) * PRICING_PAGE_SIZE: page * PRICING_PAGE_SIZE]
    else:
        order = [db.case((PriceItem.category == UNCONFIRMED, 1), else_=0)] if search else []    # confirmed items before Cooper's catalog
        for key in PRICING_SORTS[sort]():
            order.append(key.desc() if direction == "desc" else key.asc())
        order.append(PriceItem.id)
        ids = [row[0] for row in query.order_by(*order).offset((page - 1) * PRICING_PAGE_SIZE).limit(PRICING_PAGE_SIZE).all()]
        rows = {item.id: item for item in PriceItem.query.filter(PriceItem.id.in_(ids or [0]))
                .options(db.defer(PriceItem.specs_json), db.selectinload(PriceItem.service_links), db.selectinload(PriceItem.supplier_parts)).all()}
        items = [rows[i] for i in ids if i in rows]
    page_args = {k: v for k, v in request.args.items() if k != "page"}
    last_catalog = PriceSyncRun.query.filter_by(mode="catalog").order_by(PriceSyncRun.id.desc()).first()
    return render_template("pricing.html", items=items, categories=categories, suppliers=suppliers, search=search, selected_category=category, selected_supplier=supplier, selected_unit=unit, selected_sort=sort, selected_direction=direction, review_duplicates=review_duplicates, duplicate_pairs=duplicate_pairs, labor_rate=get_labor_rate(), tool_count=ToolCatalog.query.filter_by(active=True).count(), active_sync=active_sync, latest_sync=latest_sync,
                           total_items=total_items, page=page, page_count=page_count, page_args=page_args, unconfirmed_count=unconfirmed_count,
                           unconfirmed_label=UNCONFIRMED, caden_unconfirmed=caden_uses_unconfirmed(), kohler_price_choices=KOHLER_PRICE_CHOICES, kohler_parts_choices=KOHLER_PARTS_CHOICES, catalog_batch=CATALOG_BATCH, catalog_batch_max=CATALOG_BATCH_MAX, last_catalog=last_catalog, catalog_done_count=len(catalog_done()))


# ---- 1.78.0: Kohler's price list uploaded on the Pricing Sheet (the user, Dec 11, 2026: "on the pricing sheet id like to be able to uplaod
# this document to add / update kohler generator pricing to the sheet"). Upload -> a review of what would be added and what would change ->
# Apply (a person's press) writes only the ticked rows. Never deletes, never changes an item's name, labor or category.
KOHLER_SUPPLIER = "Kohler"
KOHLER_PRICE_CHOICES = [("list", "List Price"), ("net", "Net Price"), ("msrp", "MSRP"), ("map", "MAP")]
KOHLER_PARTS_CHOICES = [("existing", "Update only the parts already on the Pricing Sheet"), ("skip", "Skip the Aftermarket Parts tab"),
                        ("all", "Add every aftermarket part (thousands)")]
KOHLER_KEEP = 10


def kohler_dir():
    path = os.path.join(app.instance_path, "pricelists")
    os.makedirs(path, exist_ok=True)
    return path


def kohler_existing():
    """{part number (upper): PriceItem} for every active item that carries a Kohler part number (its supplier part, Cooper's part
    number field, or "(PART)" at the end of its name)."""
    found = {}
    rows = db.session.query(SupplierPartNumber.part_number, PriceItem).join(PriceItem).filter(
        PriceItem.active.is_(True), db.func.lower(SupplierPartNumber.supplier).like("kohler%")).all()
    for number, item in rows:
        found.setdefault(number.strip().upper(), item)
    for item in PriceItem.query.filter(PriceItem.active.is_(True), db.or_(PriceItem.name.ilike("%kohler%"), PriceItem.cooper_part_number != "")).all():
        tail = re.search(r"\(([A-Za-z0-9][A-Za-z0-9\-./]{2,59})\)\s*$", item.name or "")
        if tail and "kohler" in item.name.lower():
            found.setdefault(tail.group(1).upper(), item)
        if item.cooper_part_number:
            found.setdefault(item.cooper_part_number.strip().upper(), item)
    return found


def kohler_plan(rows, column, multiplier, parts_mode):
    """What the upload would do: [{part, name, category, price, item_id, old_price, action}] with action new · change · same · skip."""
    existing = kohler_existing()
    plan = []
    for row in rows:
        if row["kind"] == "part" and parts_mode == "skip":
            continue
        price = pricelists.pick_price(row, column, multiplier)
        if price is None and row.get("net"):
            price = round(row["net"], 2)          # a row priced only by Net ("multiplier does not apply"): Kohler's own figure
        if price is None:
            continue
        item = existing.get(row["part"].upper())
        if item is None:
            action = "skip" if row["kind"] == "part" and parts_mode == "existing" else "new"
        else:
            action = "same" if abs((item.price or 0) - price) < 0.005 else "change"
        plan.append({"part": row["part"], "name": row["name"], "category": row["category"], "kind": row["kind"], "price": price,
                     "item_id": item.id if item else None, "item_name": item.name if item else "", "old_price": item.price if item else None,
                     "action": action})
    return plan


def kohler_load(token):
    if not re.fullmatch(r"[a-f0-9]{24}", token or ""):
        abort(404)
    path = os.path.join(kohler_dir(), f"kohler-{token}.json")
    if not os.path.exists(path):
        abort(404)
    with open(path, encoding="utf-8") as handle:
        return json.load(handle), path


@app.route("/quoting/pricing/kohler", methods=["POST"])
@login_required
def kohler_upload():
    check_csrf()
    upload = request.files.get("price_list")
    column = request.form.get("column", "list")
    column = column if column in dict(KOHLER_PRICE_CHOICES) else "list"
    parts_mode = request.form.get("parts", "existing")
    parts_mode = parts_mode if parts_mode in dict(KOHLER_PARTS_CHOICES) else "existing"
    multiplier = _num(request.form.get("multiplier"), 1) or 1
    back = url_for("pricing_sheet") + "#kohler"
    if not upload or not upload.filename:
        flash("Choose Kohler's price list (.xlsx) to upload.", "error")
        return redirect(back)
    if not upload.filename.lower().endswith(".xlsx"):
        flash("Upload the price list as Kohler sends it: an Excel .xlsx file.", "error")
        return redirect(back)
    if not 0 < multiplier <= 5:
        flash("The multiplier is what Kohler's price is multiplied by (0.62 for 62%); it must be above 0 and at most 5.", "error")
        return redirect(back)
    data = upload.read(30 * 1024 * 1024 + 1)
    if len(data) > 30 * 1024 * 1024:
        flash("That file is over 30 MB.", "error")
        return redirect(back)
    try:
        rows = pricelists.kohler_rows(pricelists.read_xlsx(data))
    except pricelists.PriceListError as error:
        flash(str(error), "error")
        return redirect(back)
    plan = kohler_plan(rows, column, multiplier, parts_mode)
    token = secrets.token_hex(12)
    record = {"token": token, "made_at": datetime.utcnow().isoformat(timespec="seconds"), "by": current_user.username,
              "file": secure_filename(upload.filename)[:120], "column": column, "multiplier": multiplier, "parts": parts_mode, "applied_at": "", "plan": plan}
    with open(os.path.join(kohler_dir(), f"kohler-{token}.json"), "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    kept = sorted((f for f in os.listdir(kohler_dir()) if f.startswith("kohler-")), key=lambda f: os.path.getmtime(os.path.join(kohler_dir(), f)))
    for old in kept[:-KOHLER_KEEP]:
        os.remove(os.path.join(kohler_dir(), old))
    return redirect(url_for("kohler_review", token=token))


@app.route("/quoting/pricing/kohler/<token>")
@login_required
def kohler_review(token):
    record, _path = kohler_load(token)
    plan = record["plan"]
    groups = {a: [(i, r) for i, r in enumerate(plan) if r["action"] == a] for a in ("new", "change", "same", "skip")}
    return render_template("kohler_review.html", record=record, groups=groups, price_choices=dict(KOHLER_PRICE_CHOICES),
                           parts_choices=dict(KOHLER_PARTS_CHOICES))


@app.route("/quoting/pricing/kohler/<token>/apply", methods=["POST"])
@login_required
def kohler_apply(token):
    check_csrf()
    record, path = kohler_load(token)
    if record.get("applied_at"):
        flash("This upload was already applied.", "error")
        return redirect(url_for("kohler_review", token=token))
    ticked = {int(i) for i in request.form.getlist("take") if str(i).isdigit()}
    plan = record["plan"]
    added = changed = 0
    stamp = f"{datetime.utcnow():%b %-d, %Y}"
    for i in sorted(ticked):
        if i >= len(plan):
            continue
        row = plan[i]
        if row["action"] == "change":
            item = db.session.get(PriceItem, row["item_id"])
            if item is None or not item.active:
                continue
            item.price = row["price"]
            if not any(p.supplier.lower().startswith("kohler") and p.part_number.upper() == row["part"].upper() for p in item.supplier_parts):
                item.supplier_parts.append(SupplierPartNumber(supplier=KOHLER_SUPPLIER, part_number=row["part"]))
            changed += 1
        elif row["action"] == "new":
            lookup = normalize_item_name(row["name"])
            if PriceItem.query.filter_by(lookup_key=lookup).first() is not None:
                continue
            item = PriceItem(name=row["name"], lookup_key=lookup, category=row["category"], unit="ea", price=row["price"], labor_hours_per_unit=0,
                             cooper_part_number="", active=True, notes=f"Added from Kohler's price list {stamp}")
            item.supplier_parts.append(SupplierPartNumber(supplier=KOHLER_SUPPLIER, part_number=row["part"]))
            db.session.add(item)
            added += 1
        if (added + changed) % 500 == 0:
            db.session.flush()
    record["applied_at"] = datetime.utcnow().isoformat(timespec="seconds")
    record["applied"] = {"added": added, "changed": changed}
    db.session.commit()
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    flash(f"Kohler's prices applied: {added} item{'' if added == 1 else 's'} added, {changed} price{'' if changed == 1 else 's'} updated. "
          "Services that use them follow on their own.", "success")
    return redirect(url_for("pricing_sheet", supplier=KOHLER_SUPPLIER))

# ---- 1.82.0: paste a list of materials and prices (the user, Dec 11, 2026: "add a little chat bot for bulk adding where i can paste a bunch
# of materials and prices and it goes to a review the proposed and adds them"). A paste (and every message after it) is read into proposed rows
# (ONE AI call when sent, after a commit; without the AI, `paste_rows_by_rules`); the review shows each as new · price change · same; nothing is
# written to the Pricing Sheet until Add the ticked rows (`paste_apply`). Never deletes; an existing item only gets its price (and a part number).
PASTE_MAX_ROWS = 300
PASTE_MAX_CHARS = 30000
PASTE_KEEP = 20
PASTE_TIMEOUT = 60
PASTE_UNITS = {"ea": "ea", "each": "ea", "pc": "ea", "pcs": "ea", "piece": "ea", "pieces": "ea", "ft": "ft", "foot": "ft", "feet": "ft",
               "lf": "ft", "roll": "roll", "rolls": "roll", "box": "box", "boxes": "box", "lb": "lb", "lbs": "lb", "pound": "lb", "job": "job"}
PASTE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["reply", "rows"], "properties": {
    "reply": {"type": "string"},
    "rows": {"type": "array", "items": {"type": "object", "additionalProperties": False,
             "required": ["name", "price", "unit", "category", "supplier", "part_number", "labor_hours"],
             "properties": {"name": {"type": "string"}, "price": {"type": ["number", "null"]}, "unit": {"type": "string"},
                            "category": {"type": "string"}, "supplier": {"type": "string"}, "part_number": {"type": "string"},
                            "labor_hours": {"type": ["number", "null"]}}}}}}
_PASTE_MONEY = re.compile(r"\$\s*(\d[\d,]*(?:\.\d+)?)")
_PASTE_TAIL = re.compile(r"(?:^|[\s:=@,|–-])(\d[\d,]*(?:\.\d{1,2})?)\s*(?:(?:/|per)\s*([a-z]+)|\s+([a-z]+))?\.?\s*$", re.I)
_PASTE_NOT_ITEM = re.compile(r"^\s*(?:sub\s*-?\s*total|total|grand total|sales tax|tax|shipping|freight|delivery|balance|amount due)\b", re.I)
_PASTE_AFTER = re.compile(r"^\s*(?:(?:/|per)\s*|\s)([a-z]+)\b", re.I)


def paste_unit(word):
    return PASTE_UNITS.get((word or "").strip().lower().rstrip("."), "")


def paste_row(name="", price=None, unit="", category="", supplier="", part="", labor=None):
    """One proposed row, cleaned: a name (≤180), a price ≥ 0 or None (never guessed), a known unit (else ea), the rest as given."""
    name = " ".join(str(name or "").split()).strip(" -–—:|,;•*")[:180]
    price = _num(price) if price not in (None, "") else None
    labor = _num(labor) if labor not in (None, "") else None
    return {"name": name, "price": round(price, 2) if price is not None else None, "unit": paste_unit(unit) or "ea",
            "category": " ".join(str(category or "").split())[:100], "supplier": " ".join(str(supplier or "").split())[:100],
            "part": " ".join(str(part or "").split())[:100], "labor": labor}


def paste_rows_by_rules(text):
    """A list read without the AI, a line at a time: a spreadsheet row (tabs: the price is the last money cell, the name the longest
    cell with letters), else "name ... $12.34", "name - 12.34 / ft", "name: 12.34 ea". A line with no price is kept without one."""
    rows = []
    for raw in (text or "").splitlines():
        line = re.sub(r"^\s*(?:[-•*]|\d+[.)])\s+", "", raw).strip()
        if not line or not re.search(r"[A-Za-z]", line) or _PASTE_NOT_ITEM.match(line):
            continue
        if "\t" in line:
            cells = [c.strip() for c in line.split("\t") if c.strip()]
            money = [c for c in cells if re.fullmatch(r"\$?\s*\d[\d,]*(?:\.\d+)?", c)]
            if not money and any(w in line.lower() for w in ("price", "cost", "item", "description")):
                continue                                             # a header row
            words = [c for c in cells if re.search(r"[A-Za-z]", c) and not paste_unit(c)]
            unit = next((paste_unit(c) for c in cells if paste_unit(c)), "")
            if words:
                rows.append(paste_row(max(words, key=len), money[-1] if money else None, unit))
            continue
        price, unit, name = None, "", line
        found = list(_PASTE_MONEY.finditer(line))
        if found:
            hit = found[-1]
            price = hit.group(1)
            after = _PASTE_AFTER.match(line[hit.end():])
            unit = paste_unit(after.group(1)) if after else ""
            name = (line[:hit.start()] + (line[hit.end():][after.end():] if after and unit else line[hit.end():])).strip()
        else:
            tail = _PASTE_TAIL.search(line)
            if tail and line[:tail.start()].strip():
                price = tail.group(1)
                unit = paste_unit(tail.group(2) or tail.group(3) or "")
                if (tail.group(3) and not unit):
                    price = None                                     # "... 12 gauge": a number followed by a word is part of the name
                else:
                    name = line[:tail.start()]
        name = re.sub(r"\s*(?:[-–—:=@|,]|\bat\b)\s*$", "", name.strip())
        last = name.split()[-1].lower() if name.split() else ""
        if not unit and price is not None and paste_unit(last) in ("roll", "box"):
            unit = paste_unit(last)                                  # "12/2 Romex 250 ft roll $118.50": the price is the roll's
        if name:
            rows.append(paste_row(name, price, unit))
    return rows[:PASTE_MAX_ROWS]


def paste_rows_by_ai(message, rows):
    """(reply, rows) from ONE AI call: the person's paste or message applied to the current proposed rows. None without the AI or when
    the call fails. Never invents a price (a row without one stays without)."""
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        return None
    categories = [c for (c,) in db.session.query(PriceItem.category).filter(PriceItem.active.is_(True), PriceItem.category != UNCONFIRMED)
                  .distinct().order_by(PriceItem.category).limit(80)]
    db.session.commit()                         # never hold the database while the AI reads
    instructions = """You help an electrical contractor's office add materials to their Pricing Sheet. They paste a list of materials and
prices (from an email, a quote, a spreadsheet, a receipt) or tell you what to change about the rows you proposed.
Return every row the Pricing Sheet should get, in order: the current rows with the person's change applied, plus any new ones they pasted.
name: the material as written, cleaned up (trade abbreviations kept: EMT, THHN, PVC, GFCI, 12/2 MC; sizes kept exactly).
price: the price per unit as a number, exactly as given (no $ sign). NEVER invent or estimate a price: null when the text gives none.
When a price is for a pack or a length (a 25-pack, a 500 ft roll) keep it as given and set the unit to match (box, roll), unless they ask for per-each.
unit: ea, ft, roll, box, lb or job. category: one of the existing categories when one clearly fits, else a short new one, else "General".
supplier and part_number: only when the text names them, else "". labor_hours: only when the text gives labor per unit, else null.
Leave out totals, tax, shipping, subtotals and header lines. reply: one or two short plain sentences saying what you did or asking about
anything unclear (never claim anything was added: the office reviews the rows and adds them)."""
    try:
        response = ask_quote_model(OpenAI(max_retries=0), instructions=instructions, timeout=PASTE_TIMEOUT,
                                   input=json.dumps({"message": message, "current_rows": rows, "existing_categories": categories}),
                                   text={"format": {"type": "json_schema", "name": "powerhouse_paste_items", "schema": PASTE_SCHEMA, "strict": True}})
        found = _json_or_none(response) or {}
    except Exception:  # noqa: BLE001
        app.logger.exception("Reading a pasted list with the AI failed; using the rules")
        return None
    if not isinstance(found.get("rows"), list):
        return None
    made = [paste_row(r.get("name"), r.get("price"), r.get("unit"), r.get("category"), r.get("supplier"), r.get("part_number"),
                      r.get("labor_hours")) for r in found["rows"] if isinstance(r, dict)]
    return str(found.get("reply") or "").strip()[:600], [r for r in made if r["name"]][:PASTE_MAX_ROWS]


def paste_dir():
    return kohler_dir()


def paste_load(token):
    if not re.fullmatch(r"[a-f0-9]{24}", token or ""):
        abort(404)
    path = os.path.join(paste_dir(), f"paste-{token}.json")
    if not os.path.exists(path):
        abort(404)
    with open(path, encoding="utf-8") as handle:
        return json.load(handle), path


def paste_save(record):
    with open(os.path.join(paste_dir(), f"paste-{record['token']}.json"), "w", encoding="utf-8") as handle:
        json.dump(record, handle)
    kept = sorted((f for f in os.listdir(paste_dir()) if f.startswith("paste-")), key=lambda f: os.path.getmtime(os.path.join(paste_dir(), f)))
    for old in kept[:-PASTE_KEEP]:
        os.remove(os.path.join(paste_dir(), old))


def paste_rows_from_form(record):
    """The review table as the person left it (names, prices … typed over), else the record's rows."""
    if "rows_sent" not in request.form:
        return record["rows"]
    rows = []
    count = request.form.get("row_count", "0")
    for i in range(min(int(count) if count.isdigit() else 0, PASTE_MAX_ROWS)):
        if request.form.get(f"row_drop_{i}"):
            continue
        row = paste_row(request.form.get(f"row_name_{i}"), request.form.get(f"row_price_{i}"), request.form.get(f"row_unit_{i}"),
                        request.form.get(f"row_category_{i}"), request.form.get(f"row_supplier_{i}"), request.form.get(f"row_part_{i}"),
                        request.form.get(f"row_labor_{i}"))
        if row["name"]:
            row["off"] = f"row_take_{i}" not in request.form
            rows.append(row)
    return rows


def paste_match(row):
    supplier_parts = [(row["supplier"] or "Other", row["part"])] if row["part"] else []
    cooper = row["part"] if "cooper" in canonical_item_name(row["supplier"]) else ""
    return find_duplicate_price_item(row["name"], cooper, supplier_parts=supplier_parts)


def paste_plan(rows):
    """Each proposed row with what Add would do: new · change (its price) · same · noprice · twice (named twice in this list)."""
    seen, plan = set(), []
    for row in rows:
        key = duplicate_name_key(row["name"])
        item = paste_match(row)
        if key in seen:
            action = "twice"
        elif row["price"] is None:
            action = "noprice"
        elif item is None or not item.active:
            action = "new"
        else:
            action = "same" if abs((item.price or 0) - row["price"]) < 0.005 else "change"
        seen.add(key)
        plan.append(dict(row, action=action, item_id=item.id if item and item.active else None,
                         item_name=item.name if item and item.active else "", old_price=item.price if item and item.active else None,
                         unconfirmed=bool(item and item.active and item.category == UNCONFIRMED)))
    return plan


@app.route("/quoting/pricing/paste", methods=["POST"])
@login_required
def paste_list():
    """Send a paste (or a message about the proposed rows). Comes back to the review; nothing is written to the Pricing Sheet."""
    check_csrf()
    message = (request.form.get("message") or "").strip()[:PASTE_MAX_CHARS]
    token = request.form.get("token", "")
    if token:
        record, _path = paste_load(token)
        record["rows"] = paste_rows_from_form(record)
    else:
        record = {"token": secrets.token_hex(12), "made_at": datetime.utcnow().isoformat(timespec="seconds"), "by": current_user.username,
                  "messages": [], "rows": [], "applied_at": "", "applied": {}}
    if record.get("applied_at"):
        flash("This list was already added. Paste a new one on the Pricing Sheet.", "error")
        return redirect(url_for("paste_review", token=record["token"]))
    if not message:
        if token:
            paste_save(record)
            return redirect(url_for("paste_review", token=token) + "#paste-rows")
        flash("Paste a list of materials and prices first.", "error")
        return redirect(url_for("pricing_sheet") + "#paste")
    record["messages"].append({"who": current_user.username, "text": message})
    answer = paste_rows_by_ai(message, [{k: r[k] for k in ("name", "price", "unit", "category", "supplier", "part", "labor")} for r in record["rows"]])
    if answer is not None:
        reply, record["rows"] = answer
        record["how"] = "ai"
    else:
        found = paste_rows_by_rules(message)
        record["rows"] = (record["rows"] + found)[:PASTE_MAX_ROWS]
        reply = (f"I read {len(found)} item{'' if len(found) == 1 else 's'} from that." if found else
                 "I couldn't find a material with a price in that.") + \
            ("" if not token else " Without the AI I can only read lists, not instructions: change the rows in the table yourself.")
        record["how"] = "rules"
    record["messages"].append({"who": "bot", "text": reply or f"{len(record['rows'])} rows are ready for you to check."})
    paste_save(record)
    return redirect(url_for("paste_review", token=record["token"]))


@app.route("/quoting/pricing/paste/<token>")
@login_required
def paste_review(token):
    record, _path = paste_load(token)
    plan = paste_plan(record["rows"])
    counts = {a: sum(1 for r in plan if r["action"] == a) for a in ("new", "change", "same", "noprice", "twice")}
    return render_template("paste_review.html", record=record, plan=plan, counts=counts, units=sorted(set(PASTE_UNITS.values())))


@app.route("/quoting/pricing/paste/<token>/apply", methods=["POST"])
@login_required
def paste_apply(token):
    """Add the ticked rows: a new one becomes a Pricing Sheet item; one already there gets its price (and the part number given). Once."""
    check_csrf()
    record, _path = paste_load(token)
    if record.get("applied_at"):
        flash("This list was already added.", "error")
        return redirect(url_for("paste_review", token=token))
    rows = paste_rows_from_form(record)
    record["rows"] = rows
    added, changed, confirmed, left = [], [], [], 0
    stamp = f"{datetime.utcnow():%b %-d, %Y}"
    taken = set()
    for row in rows:
        key = duplicate_name_key(row["name"])
        if row.get("off") or row["price"] is None or key in taken:
            left += 1
            continue
        taken.add(key)
        item = paste_match(row)
        if item is not None and item.active:
            if abs((item.price or 0) - row["price"]) >= 0.005:
                item.price = row["price"]
                changed.append(item.name)
            if confirm_sheet_item(item, "from a pasted list"):
                confirmed.append(item.name)
        else:
            if item is None:
                item = PriceItem(name=row["name"], lookup_key=normalize_item_name(row["name"]), cooper_part_number="")
                hidden = PriceItem.query.filter_by(lookup_key=item.lookup_key).first()
                item = hidden or item
            item.name, item.price, item.active = row["name"], row["price"], True
            item.category = row["category"] or "General"
            item.unit = row["unit"] or "ea"
            item.labor_hours_per_unit = row["labor"] or item.labor_hours_per_unit or 0
            item.notes = f"Added from a pasted list {stamp} by {current_user.username}"[:255]
            db.session.add(item)
            added.append(row["name"])
        if row["part"] and not any(canonical_part_number(p.part_number) == canonical_part_number(row["part"]) for p in item.supplier_parts):
            item.supplier_parts.append(SupplierPartNumber(supplier=row["supplier"] or "Other", part_number=row["part"]))
        db.session.flush()
    record["applied_at"] = datetime.utcnow().isoformat(timespec="seconds")
    record["applied"] = {"added": len(added), "changed": len(changed), "confirmed": len(confirmed), "left": left, "by": current_user.username}
    db.session.commit()
    paste_save(record)
    words = [f"{len(added)} item{'' if len(added) == 1 else 's'} added", f"{len(changed)} price{'' if len(changed) == 1 else 's'} updated"]
    if confirmed:
        words.append(f"{len(confirmed)} of Cooper's unconfirmed item{'' if len(confirmed) == 1 else 's'} confirmed")
    flash("From your list: " + ", ".join(words) + (f" ({left} left out)" if left else "") + ". Services that use them follow on their own.", "success")
    return redirect(url_for("pricing_sheet"))


PRICING_PAGE_SIZE = 250


@app.route("/quoting/labor-calculator")
@login_required
def labor_calculator():
    mike = AiAgent.query.filter(db.func.lower(AiAgent.name) == "mike").first()
    batches = LaborProposalBatch.query.order_by(LaborProposalBatch.created_at.desc()).limit(8).all()
    messages = MikeMessage.query.filter_by(user_id=current_user.id).order_by(MikeMessage.created_at.desc()).limit(30).all()[::-1]
    return render_template("labor_calculator.html", mike=mike, batches=batches, messages=messages, api_ready=bool(os.environ.get("OPENAI_API_KEY")), labor_rate=get_labor_rate())


@app.route("/quoting/labor-calculator/upload", methods=["POST"])
@login_required
def upload_labor_reference():
    check_csrf()
    mike = AiAgent.query.filter(db.func.lower(AiAgent.name) == "mike").first()
    upload = request.files.get("labor_reference")
    if mike is None or not upload or not upload.filename:
        flash("Choose a labor reference file.", "error")
        return redirect(url_for("labor_calculator"))
    extension = os.path.splitext(upload.filename)[1].lower()
    if extension not in {".pdf", ".txt", ".md", ".csv"}:
        flash("Labor references must be PDF, TXT, MD, or CSV.", "error")
        return redirect(url_for("labor_calculator"))
    upload_dir = os.path.join(basedir, "static", "uploads", "agents", str(mike.id))
    os.makedirs(upload_dir, exist_ok=True)
    stored_name = f"{secrets.token_hex(8)}-{secure_filename(upload.filename)}"
    path = os.path.join(upload_dir, stored_name); upload.save(path)
    try:
        extracted = extract_reference_text(path, extension)
    except Exception:
        app.logger.exception("Mike labor reference extraction failed"); extracted = ""
    reference = AgentReferenceFile(agent=mike, original_name=upload.filename, stored_name=stored_name, extracted_text=extracted)
    db.session.add(reference); db.session.flush()
    if not extracted:
        db.session.commit(); flash("The file was saved, but no readable text was found. Try a text-based PDF.", "error")
        return redirect(url_for("labor_calculator"))
    if not os.environ.get("OPENAI_API_KEY"):
        db.session.commit(); flash("The reference was indexed for Mike. Connect OpenAI before generating proposals.", "error")
        return redirect(url_for("labor_calculator"))
    try:
        batch = generate_labor_proposals(mike, reference)
        db.session.commit()
        flash(f"Mike prepared {len(batch.lines)} labor recommendation(s) for review." if batch.lines else "Mike indexed the file but found no supported Pricing Sheet labor changes.", "success")
    except Exception as exc:
        app.logger.exception("Labor proposal generation failed"); db.session.commit()
        flash(f"The file was indexed, but Mike could not build proposals. {describe_ai_error(exc)}", "error")
    return redirect(url_for("labor_calculator"))


@app.route("/quoting/labor-calculator/batches/<int:batch_id>/apply", methods=["POST"])
@login_required
def apply_labor_proposals(batch_id):
    check_csrf(); batch = db.get_or_404(LaborProposalBatch, batch_id)
    selected = {int(value) for value in request.form.getlist("proposal_id") if value.isdigit()}
    applied = 0
    for line in batch.lines:
        if line.id in selected and line.price_item and line.proposed_hours >= 0:
            line.price_item.labor_hours_per_unit = line.proposed_hours
            line.approved = True; applied += 1
    if applied:
        batch.status = "applied"; batch.approved_at = datetime.utcnow(); db.session.commit()
        flash(f"Applied {applied} approved labor-rate update(s) to the Pricing Sheet.", "success")
    else:
        flash("Select at least one recommendation to apply.", "error")
    return redirect(url_for("labor_calculator"))


@app.route("/quoting/labor-calculator/ask", methods=["POST"])
@login_required
def ask_mike():
    check_csrf(); question = request.form.get("question", "").strip()
    if not question:
        flash("Ask Mike a labor-time question.", "error"); return redirect(url_for("labor_calculator"))
    mike = AiAgent.query.filter(db.func.lower(AiAgent.name) == "mike", AiAgent.active.is_(True)).first()
    db.session.add(MikeMessage(user=current_user, role="user", content=question)); db.session.commit()
    if mike is None or not os.environ.get("OPENAI_API_KEY"):
        answer = "Mike is not available until the AI connection and agent are active. Your question was saved."
    else:
        try:
            answer = ask_mike_labor_question(mike, question)
        except Exception as exc:
            app.logger.exception("Mike labor question failed"); answer = f"I could not answer that yet. {describe_ai_error(exc)}"
    db.session.add(MikeMessage(user=current_user, role="assistant", content=answer)); db.session.commit()
    return redirect(url_for("labor_calculator"))


@app.route("/quoting/pricing/cooper-account", methods=["GET", "POST"])
@login_required
def cooper_account():
    credential = SupplierCredential.query.filter_by(supplier="cooper").first()
    if request.method == "POST":
        check_csrf()
        username = request.form.get("username", "").strip()
        password = request.form.get("password", "")
        if not username:
            flash("Cooper username is required.", "error")
        elif not password and credential is None:
            flash("Cooper password is required the first time.", "error")
        else:
            credential = credential or SupplierCredential(supplier="cooper")
            credential.username = username
            if password:
                credential.encrypted_password = encrypt_supplier_password(password)
            credential.last_test_ok = None; credential.last_error = ""
            db.session.add(credential); db.session.commit()
            flash("Cooper account saved securely. Test the connection before checking prices.", "success")
            return redirect(url_for("cooper_account"))
    return render_template("cooper_account.html", cooper=credential, cooper_username=credential.username if credential else "")


@app.route("/quoting/pricing/cooper-account/test", methods=["POST"])
@login_required
def test_cooper_account():
    check_csrf(); credential = SupplierCredential.query.filter_by(supplier="cooper").first()
    if credential is None:
        flash("Add a Cooper account first.", "error"); return redirect(url_for("cooper_account"))
    try:
        with CooperBrowserPricingClient(credential.username, decrypt_supplier_password(credential.encrypted_password)) as supplier:
            supplier.login()
        credential.last_test_ok = True; credential.last_error = ""; flash("Cooper connection successful. Account pricing is available.", "success")
    except Exception as exc:
        credential.last_test_ok = False; credential.last_error = supplier_error_message(exc); flash(f"Cooper connection failed: {credential.last_error}", "error")
    credential.last_tested_at = datetime.utcnow(); db.session.commit()
    return redirect(url_for("cooper_account"))


@app.route("/quoting/pricing/cooper-sync", methods=["POST"])
@login_required
def check_cooper_prices():
    check_csrf()
    only_zero_prices = request.form.get("scope") == "new"
    only_selected = request.form.get("scope") == "selected"
    selected_ids = sorted({int(v) for v in request.form.getlist("item_ids[]") + request.form.get("item_ids", "").split(",") if str(v).strip().isdigit()})
    expire_stale_cooper_runs()
    active = PriceSyncRun.query.filter(PriceSyncRun.status.in_(("queued", "running"))).order_by(PriceSyncRun.updated_at.desc()).first()
    if active and active.mode == "pictures" and active.status == "queued":
        # pictures asked for by themselves and not started: this request goes first, and those items are asked for again later
        PriceItem.query.filter(PriceItem.id.in_(active.item_ids or [0])).update({PriceItem.picture_asked_at: None}, synchronize_session=False)
        active.status = "cancelled"; append_sync_log(active, "Replaced by an Update from Cooper; the pictures are asked for again later.")
        db.session.commit(); active = None
    if active:
        return jsonify({"error":"A Cooper price check is already queued or running.", "batch_id":active.batch_id, "status_url":url_for("cooper_sync_status", batch_id=active.batch_id), "preview_url":url_for("cooper_sync_preview", batch_id=active.batch_id)}), 409
    priced_query = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.cooper_part_number != "")
    if only_zero_prices:
        priced_query = priced_query.filter(PriceItem.price <= 0)
    if only_selected:
        priced_query = priced_query.filter(PriceItem.id.in_(selected_ids or [0]))
    priced_items = priced_query.order_by(PriceItem.name).all()
    if not priced_items:
        message = ("None of the selected items has a Cooper part number." if only_selected else
                   "No $0 Pricing Sheet items have a Cooper part number." if only_zero_prices else "No Pricing Sheet items have a Cooper part number yet.")
        if request.accept_mimetypes.best == "application/json":
            return jsonify({"error": message}), 400
        flash(message, "error"); return redirect(url_for("pricing_sheet"))
    batch = PriceSyncBatch(supplier="cooper", created_by=current_user)
    db.session.add(batch); db.session.flush()
    skipped = len(selected_ids) - len(priced_items) if only_selected else 0
    scope_label = ("selected items" + (f" ({skipped} without a Cooper part number left out)" if skipped else "")) if only_selected else "$0/new items only" if only_zero_prices else "all Cooper items"
    run = PriceSyncRun(batch=batch, total=len(priced_items), only_zero_prices=only_zero_prices,
                       item_ids_json=json.dumps([item.id for item in priced_items]) if only_selected else "",
                       activity_log=json.dumps([(f"Cooper update queued for {len(priced_items)} {scope_label}: prices come back for your review, "
                                                 "pictures are saved as they are found. Waiting for the office listener.") if only_selected else
                                                f"Price check queued for {len(priced_items)} {scope_label}. Waiting for the office listener."]))
    db.session.add(run); db.session.commit()
    return jsonify({"batch_id": batch.id, "status_url": url_for("cooper_sync_status", batch_id=batch.id), "preview_url": url_for("cooper_sync_preview", batch_id=batch.id)})


@app.route("/quoting/pricing/cooper-sync/<int:batch_id>/cancel", methods=["POST"])
@login_required
def cancel_cooper_price_sync(batch_id):
    check_csrf(); batch = db.get_or_404(PriceSyncBatch, batch_id)
    if batch.run and batch.run.status in ("queued", "running"):
        batch.run.status = "cancelled"
        append_sync_log(batch.run, "Price check cancelled from the Pricing Sheet.")
        db.session.commit()
        flash("Cooper price check cancelled.", "success")
    return redirect(url_for("pricing_sheet"))


@app.route("/quoting/pricing/cooper-sync/<int:batch_id>/status")
@login_required
def cooper_sync_status(batch_id):
    batch = db.get_or_404(PriceSyncBatch, batch_id)
    run = batch.run
    if run is None:
        return jsonify({"status":"complete", "current":len(batch.rows), "total":len(batch.rows), "logs":["Legacy price check complete."], "preview_url":url_for("cooper_sync_preview", batch_id=batch.id)})
    try: logs = json.loads(run.activity_log or "[]")
    except (TypeError, json.JSONDecodeError): logs = []
    catalog = run.mode == "catalog"
    return jsonify({"status":run.status, "current":run.current, "total":run.total, "logs":logs[-35:], "error":run.error_message, "mode": run.mode,
                    "preview_url": url_for("pricing_sheet", category=UNCONFIRMED) if catalog else url_for("cooper_sync_preview", batch_id=batch.id),
                    "preview_label": "See the items added" if catalog else "Review proposed prices"})


@app.route("/quoting/pricing/cooper-sync/<int:batch_id>")
@login_required
def cooper_sync_preview(batch_id):
    batch = db.get_or_404(PriceSyncBatch, batch_id)
    order = JobMaterialOrder.query.filter_by(update_batch_id=batch.id).first()
    if batch.run and batch.run.status in ("queued", "running"):
        return redirect(url_for("job_material_order", job_id=order.job_id) + "#cooper-update" if order else url_for("pricing_sheet", sync=batch.id))
    return render_template("cooper_sync_preview.html", batch=batch, job_order=order)


@app.route("/quoting/pricing/cooper-sync/<int:batch_id>/apply", methods=["POST"])
@login_required
def apply_cooper_prices(batch_id):
    check_csrf(); batch = db.get_or_404(PriceSyncBatch, batch_id)
    if batch.applied_at:
        flash("This Cooper price check was already applied.", "error"); return redirect(url_for("cooper_sync_preview", batch_id=batch.id))
    selected = {int(value) for value in request.form.getlist("row_id") if value.isdigit()}
    changed = 0
    for row in batch.rows:
        if row.id in selected and row.status == "matched" and row.new_price is not None:
            row.price_item.price = row.new_price; row.status = "applied"; changed += 1
    batch.applied_at = datetime.utcnow()
    order = JobMaterialOrder.query.filter_by(update_batch_id=batch.id).first()
    if order:                                   # the job's own list takes the new prices of the materials it updated
        applied = {row.price_item_id: row.new_price for row in batch.rows if row.status == "applied"}
        for item in order.items:
            if item.price_item_id in applied:
                item.unit_price = applied[item.price_item_id]
        if applied:
            material_list_changed(order)
    db.session.commit()
    flash(f"Applied {changed} Cooper price update(s). Linked services now use the new prices." + (" The job's material list uses them too." if order else ""), "success")
    return redirect(url_for("job_material_order", job_id=order.job_id) if order else url_for("pricing_sheet"))


@app.route("/quoting/pricing/labor-rate", methods=["POST"])
@login_required
def update_labor_rate():
    check_csrf()
    try:
        rate = max(float(request.form.get("labor_rate", "0")), 0)
    except ValueError:
        flash("Labor rate must be a number.", "error")
        return redirect(url_for("pricing_sheet"))
    set_company_setting("labor_rate", f"{rate:.2f}")
    flash(f"Labor rate updated to ${rate:,.2f} per hour.", "success")
    back = request.form.get("next", "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("labor_calculator"))


@app.route("/quoting/pricing/new", methods=["POST"])
@login_required
def create_price_item():
    check_csrf()
    error, item = save_price_item_from_form()
    if error:
        flash(error, "error")
    else:
        flash(f'Added "{item.name}" to the pricing sheet.', "success")
    back = request.form.get("next", "")
    if back.startswith("/") and not back.startswith("//"):            # added for a quote: back to it, where it can be matched
        return redirect(back)
    return redirect(url_for("pricing_sheet"))


@app.route("/quoting/pricing/<int:item_id>/edit", methods=["POST"])
@login_required
def edit_price_item(item_id):
    check_csrf()
    item = db.get_or_404(PriceItem, item_id)
    error, item = save_price_item_from_form(item)
    if request.headers.get("X-Requested-With") == "fetch":
        if error:
            db.session.rollback()
            item = db.session.get(PriceItem, item_id)
        return jsonify({"ok": not error, "error": error or "", "row": render_template("_price_row.html", item=item)}), (400 if error else 200)
    flash(error or f'Updated "{item.name}" everywhere it is used.', "error" if error else "success")
    return redirect(url_for("pricing_sheet"))


@app.route("/quoting/pricing/<int:item_id>/profile", methods=["GET", "POST"])
@login_required
def price_item_profile(item_id):
    """Everything stored about one material: picture, prices, suppliers, lumens, Cooper's details, where it is used.
    Opened from the (i) next to it (in a window) or on its own. Lumens can be typed here (and are then never replaced)."""
    item = db.get_or_404(PriceItem, item_id)
    if request.method == "POST" and request.form.get("client_line_sent"):
        check_csrf()
        item.client_line = " ".join(request.form.get("client_line", "").split())[:300]
        db.session.commit()
        flash(f"Client-facing wording for {item.name} saved." if item.client_line else f"Client-facing wording cleared for {item.name}.", "success")
        back = request.form.get("next", "")
        return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("price_item_profile", item_id=item.id))
    if request.method == "POST":
        check_csrf()
        raw = request.form.get("lumens", "").replace(",", "").strip()
        try:
            typed = float(raw) if raw else None
        except ValueError:
            typed = -1
        if typed is not None and not 50 <= typed <= 200000:
            flash("Lumens must be a number between 50 and 200,000.", "error")
        else:
            item.lumens = typed
            item.lumens_source = "typed" if typed else ""
            db.session.commit()
            flash(f"Lumens for {item.name} saved." if typed else f"Lumens cleared for {item.name}.", "success")
        back = request.form.get("next", "")
        return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("price_item_profile", item_id=item.id))
    checks = (db.session.query(PriceSyncRow, PriceSyncBatch).join(PriceSyncBatch, PriceSyncRow.batch_id == PriceSyncBatch.id)
              .filter(PriceSyncRow.price_item_id == item.id).order_by(PriceSyncBatch.created_at.desc()).limit(8).all())
    on_quotes = QuoteOptionService.query.filter_by(price_item_id=item.id).count()
    template = "_price_profile.html" if request.args.get("partial") else "price_profile.html"
    return render_template(template, item=item, checks=checks, on_quotes=on_quotes, unconfirmed_label=UNCONFIRMED)


@app.route("/quoting/pricing/<int:item_id>/delete", methods=["POST"])
@login_required
def delete_price_item(item_id):
    check_csrf()
    item = db.get_or_404(PriceItem, item_id)
    name = item.name
    removed_lines = 0
    for link in list(item.service_links):
        if link.service_item:
            db.session.delete(link.service_item)
            removed_lines += 1
    item.active = False
    db.session.commit()
    flash(f'Removed "{name}" from the Pricing Sheet and {removed_lines} linked service material line(s). Confirmed quote history was preserved.', "success")
    return redirect(url_for("pricing_sheet"))


PRICE_IMAGE_DIR = os.path.join(basedir, "static", "uploads", "price-items")
PRICE_IMAGE_TYPES = ((b"\xff\xd8\xff", "jpg"), (b"\x89PNG\r\n\x1a\n", "png"), (b"GIF87a", "gif"), (b"GIF89a", "gif"))
PRICE_IMAGE_MAX = 3 * 1024 * 1024


def image_kind(data):
    """'jpg' · 'png' · 'gif' · 'webp' from the file's own bytes, or '' when it is not a picture we keep."""
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return next((kind for magic, kind in PRICE_IMAGE_TYPES if data.startswith(magic)), "")


def save_price_item_image(item, data, source):
    """Store a picture for a Pricing Sheet item. Returns an error sentence or ''."""
    kind = image_kind(data or b"")
    if not kind:
        return "That file is not a JPEG, PNG, GIF or WebP picture."
    if len(data) > PRICE_IMAGE_MAX:
        return "That picture is larger than 3 MB."
    os.makedirs(PRICE_IMAGE_DIR, exist_ok=True)
    name = "%d-%s.%s" % (item.id, hashlib.sha256(data).hexdigest()[:12], kind)
    with open(os.path.join(PRICE_IMAGE_DIR, name), "wb") as handle:
        handle.write(data)
    item.image_path = "uploads/price-items/" + name
    item.image_source = source
    return ""


@app.route("/quoting/pricing/<int:item_id>/image", methods=["POST"])
@login_required
def upload_price_item_image(item_id):
    check_csrf()
    item = db.get_or_404(PriceItem, item_id)
    upload = request.files.get("image")
    error = save_price_item_image(item, upload.read() if upload else b"", "upload") if upload else "Choose a picture."
    if not error:
        db.session.commit()
    if request.headers.get("X-Requested-With") == "fetch":
        return jsonify({"ok": not error, "error": error, "row": render_template("_price_row.html", item=item)}), (400 if error else 200)
    flash(error or f'Picture saved for "{item.name}".', "error" if error else "success")
    return redirect(url_for("pricing_sheet"))


@app.route("/quoting/pricing/remove-selected", methods=["POST"])
@login_required
def remove_selected_price_items():
    check_csrf()
    ids = {int(v) for v in request.form.getlist("item_ids[]") + request.form.get("item_ids", "").split(",") if str(v).strip().isdigit()}
    removed, lines = [], 0
    for item in PriceItem.query.filter(PriceItem.id.in_(ids or [0]), PriceItem.active.is_(True)).all():
        for link in list(item.service_links):
            if link.service_item:
                db.session.delete(link.service_item)
                lines += 1
        item.active = False
        removed.append(item.name)
    db.session.commit()
    if removed:
        flash(f"Removed {len(removed)} item{'s' if len(removed) != 1 else ''} from the Pricing Sheet"
              + (f" and {lines} linked service material line{'s' if lines != 1 else ''}" if lines else "")
              + ". Confirmed quote history was preserved.", "success")
    else:
        flash("Select at least one item to remove.", "error")
    return redirect(url_for("pricing_sheet"))


@app.route("/quoting/pricing/cleanup-duplicates", methods=["POST"])
@login_required
def cleanup_duplicate_price_items():
    check_csrf()
    groups = []
    for item in PriceItem.query.filter_by(active=True).order_by(PriceItem.id).all():
        item_parts = {(canonical_item_name(row.supplier), canonical_part_number(row.part_number)) for row in item.supplier_parts if canonical_part_number(row.part_number)}
        matching = next((group for group in groups if canonical_item_name(group[0].name) == canonical_item_name(item.name) or bool(item_parts & {(canonical_item_name(row.supplier), canonical_part_number(row.part_number)) for row in group[0].supplier_parts if canonical_part_number(row.part_number)})), None)
        if matching is None:
            groups.append([item])
        else:
            matching.append(item)
    merged = 0
    for group in groups:
        if len(group) < 2:
            continue
        keeper = max(group, key=lambda row: (len(row.service_links) + len(row.quote_lines), bool(row.labor_hours_per_unit), row.updated_at or datetime.min, -row.id))
        for duplicate in group:
            if duplicate.id == keeper.id:
                continue
            if not keeper.labor_hours_per_unit and duplicate.labor_hours_per_unit:
                keeper.labor_hours_per_unit = duplicate.labor_hours_per_unit
            for link in list(duplicate.service_links):
                line = link.service_item
                existing = next((candidate.service_item for candidate in keeper.service_links if candidate.service_item.service_id == line.service_id), None)
                if existing:
                    existing.quantity += line.quantity
                    if line.notes and line.notes not in existing.notes:
                        existing.notes = "; ".join(filter(None, [existing.notes, line.notes]))
                    db.session.delete(line)
                else:
                    link.price_item = keeper
                    line.name = keeper.name; line.unit = keeper.unit; line.unit_price = keeper.price
            for quote_line in list(duplicate.quote_lines):
                quote_line.price_item = keeper
            PriceSyncRow.query.filter_by(price_item_id=duplicate.id).update({"price_item_id": keeper.id})
            duplicate.active = False
            merged += 1
    db.session.commit()
    flash(f'Cleaned up {merged} duplicate Pricing Sheet item(s).' if merged else 'No exact duplicate names or matching supplier part numbers were found.', "success")
    return redirect(url_for("pricing_sheet"))


@app.route("/quoting/services/new", methods=["GET", "POST"])
@login_required
def create_service():
    if request.method == "POST":
        check_csrf()
        service = Service()
        error = populate_service_from_form(service)
        if error:
            flash(error, "error")
            return render_template("service_form.html", service=None, form=request.form, pricing_items=[], tool_catalog=ToolCatalog.query.filter_by(active=True).order_by(ToolCatalog.name).all(), return_quote_id=request.form.get("return_quote_id", type=int), return_missing_key=request.form.get("return_missing_key", "")), 400
        db.session.add(service)
        db.session.commit()
        flash(f'Created service "{service.name}".', "success")
        flash_sheet_additions()
        quote_id = request.form.get("return_quote_id", type=int)
        quote = db.session.get(Quote, quote_id) if quote_id else None
        if quote and quote.status == "draft":
            quote.messages.append(QuoteMessage(role="assistant", content=f'New service #{service.id} "{service.name}" is now available. Use it when repairing or reworking the quote.'))
            db.session.commit()
            flash("The new service is ready. Select it in Missing pricing and enter the quantity.", "success")
            return redirect(url_for("quote_assistant", job_id=quote.job_id, repair=request.form.get("return_missing_key", "")))
        return redirect(url_for("service_detail", service_id=service.id))
    form = {"name": request.args.get("name", ""), "category": "Quote repair", "example_quantity": "1 unit"}
    return render_template("service_form.html", service=None, form=form, pricing_items=[], tool_catalog=ToolCatalog.query.filter_by(active=True).order_by(ToolCatalog.name).all(), return_quote_id=request.args.get("quote_id", type=int), return_missing_key=request.args.get("missing_key", ""))


@app.route("/quoting/services/<int:service_id>")
@login_required
def service_detail(service_id):
    service = db.get_or_404(Service, service_id)
    wanted = request.args.get("render", type=int)
    render = next((r for r in service.renders if r.id == wanted), None) or (service.renders[0] if service.renders else None)
    return render_template("service_detail.html", service=service, render=render, render_data=render_view(render) if render else None,
                           ai_ready=bool(OpenAI is not None and os.environ.get("OPENAI_API_KEY")),
                           picture_watch=ask_cooper_for_pictures([item.catalog_item for item in service.items if item.catalog_item]))


SERVICE_CHECKLIST_CATEGORIES = [
    ("Wire & Cable", "≈", ("wire", "cable", "romex", "thhn", "thwn", "ser ", "seu ", "uf-b", "uf cable", "mc cable", "bx", "cat5", "cat6")),
    ("Conduit & Raceways", "∥", ("conduit", "emt", "raceway", "wiremold", "liquidtight", "liquid tight", "flex conduit", "rigid conduit", "pvc pipe")),
    ("Fittings & Connectors", "⊙", ("connector", "coupling", "bushing", "locknut", "lock nut", "adapter", "conduit body", "lb body", "strap", "clamp", "fitting")),
    ("Panels, Breakers & Disconnects", "▦", ("breaker", "panel", "load center", "loadcenter", "disconnect", "fuse", "fused")),
    ("Service Equipment", "ϟ", ("meter socket", "meter base", "weatherhead", "service head", "mast", "service entrance")),
    ("Lighting", "☼", ("light", "fixture", "wafer", "lamp", "bulb", "led", "ballast", "driver", "sconce", "chandelier")),
    ("Devices & Controls", "◉", ("receptacle", "outlet", "switch", "dimmer", "gfci", "afci", "occupancy", "sensor", "thermostat", "contactor", "relay")),
    ("Boxes, Covers & Plates", "□", ("junction box", "device box", "old work box", "new work box", "handy box", "pull box", "cover", "mud ring", "plaster ring", "wall plate", "faceplate")),
    ("Grounding & Bonding", "⌁", ("ground", "bond", "grounding", "ground rod", "acorn", "intersystem")),
    ("Fasteners & Consumables", "+", ("screw", "anchor", "bolt", "washer", "nut", "tape", "wire nut", "wirenut", "sealant", "caulk", "lubricant", "label", "zip tie", "cable tie")),
]


def build_service_order_checklist(service):
    grouped = {label: {"label": label, "icon": icon, "items": []} for label, icon, _ in SERVICE_CHECKLIST_CATEGORIES}
    grouped["Other Materials"] = {"label": "Other Materials", "icon": "◇", "items": []}
    for item in service.items:
        searchable = " ".join(filter(None, [item.current_name, item.notes, item.catalog_item.category if item.catalog_item else ""])).casefold()
        label = next((category for category, _, keywords in SERVICE_CHECKLIST_CATEGORIES if any(keyword in searchable for keyword in keywords)), "Other Materials")
        grouped[label]["items"].append(item)
    for group in grouped.values():
        group["items"].sort(key=lambda item: item.current_name.casefold())
    return [group for group in grouped.values() if group["items"]]


@app.route("/quoting/services/<int:service_id>/order-checklist")
@login_required
def service_order_checklist(service_id):
    service = db.get_or_404(Service, service_id)
    return render_template("service_order_checklist.html", service=service, checklist_groups=build_service_order_checklist(service))


SPOTS_PER_PART = 200
RENDER_IMAGE_MODEL_DEFAULT = "gpt-image-1"
RENDER_PICTURES = {".png", ".jpg", ".jpeg", ".webp"}
RENDER_STALE_MINUTES = 15


def render_parts(service):
    return [{"name": item.current_name, "quantity": item.quantity, "unit": item.current_unit} for item in service.items]


def render_prompt(service, parts):
    lines = "\n".join(f"- {part['quantity']:g} {part['unit']} {part['name']}" for part in parts) or "- (no parts listed)"
    return (f"Edit this photo of an existing electrical installation to show it after this work is done: {service.name}. "
            f"{service.description or ''}\n\nInstall these parts, neatly and to code, the way a licensed electrician would:\n{lines}\n\n"
            "Keep the same wall, viewpoint, lighting and surroundings; change only what the work changes. Photorealistic, "
            "like a photo taken right after the job. Show wiring dressed neatly, fittings, locknuts and connectors where they "
            "belong. Do not add any text, labels, arrows or logos.")


def find_render_hotspots(client, image_bytes, parts):
    """Where each listed part is in the picture: [{part, x, y, w, h, note}] in % of the picture. Parts are referred to by
    their number in the list, so the AI can't invent one; a box outside the picture is dropped."""
    if not parts:
        return []
    numbered = "\n".join(f"{index}: {part['name']}" for index, part in enumerate(parts))
    schema = {"type": "object", "additionalProperties": False, "required": ["spots"], "properties": {"spots": {"type": "array", "items": {
        "type": "object", "additionalProperties": False, "required": ["part", "x", "y", "w", "h", "note"],
        "properties": {"part": {"type": "integer"}, "x": {"type": "number"}, "y": {"type": "number"}, "w": {"type": "number"}, "h": {"type": "number"},
                       "note": {"type": "string"}}}}}}
    response = client.responses.create(
        model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
        instructions=("You look at a picture of a finished electrical installation and find where each listed part is. "
                      "For every place a part can be seen, give a box: x, y = its top-left corner and w, h = its size, all as "
                      "percentages (0-100) of the picture's width and height. A part seen in several places gets several boxes. "
                      "Leave out a part you cannot see. note: a few words on what is there (e.g. 'locknut on the left knockout')."),
        input=[{"role": "user", "content": [{"type": "input_text", "text": "Parts, by number:\n" + numbered},
                                             {"type": "input_image", "image_url": "data:image/png;base64," + base64.b64encode(image_bytes).decode("ascii")}]}],
        text={"format": {"type": "json_schema", "name": "part_hotspots", "schema": schema, "strict": True}})
    found = []
    for spot in json.loads(response.output_text).get("spots", [])[:120]:
        try:
            index = int(spot["part"]); x, y, w, h = (float(spot[k]) for k in ("x", "y", "w", "h"))
        except (KeyError, TypeError, ValueError):
            continue
        if not 0 <= index < len(parts) or w <= 0 or h <= 0:
            continue
        left, top, right, bottom = max(x, 0.0), max(y, 0.0), min(x + w, 100.0), min(y + h, 100.0)
        if right - left < 0.5 or bottom - top < 0.5 or (right - left) * (bottom - top) < 0.5 * w * h:
            continue                                   # mostly outside the picture: not a box to trust
        x, y, w, h = left, top, right - left, bottom - top
        found.append({"part": parts[index]["name"], "x": round(x, 2), "y": round(y, 2), "w": round(w, 2), "h": round(h, 2), "note": str(spot.get("note") or "")[:120]})
    return found


def _render_worker(render_id):
    with app.app_context():
        render = db.session.get(ServiceRender, render_id)
        try:
            folder = os.path.join(app.static_folder, "uploads", "services")
            client = OpenAI()
            with open(os.path.join(folder, render.photo_filename), "rb") as photo:
                result = client.images.edit(model=os.environ.get("OPENAI_IMAGE_MODEL", RENDER_IMAGE_MODEL_DEFAULT), image=photo,
                                            prompt=render_prompt(render.service, render.parts))
            image_bytes = base64.b64decode(result.data[0].b64_json)
            name = f"{secrets.token_hex(8)}-after.png"
            with open(os.path.join(folder, name), "wb") as handle:
                handle.write(image_bytes)
            render.image_filename = name
            render.status = "done"
            db.session.commit()
            try:
                render.hotspots_json = json.dumps(find_render_hotspots(client, image_bytes, render.parts))
            except Exception as exc:  # noqa: BLE001 — the picture is still worth having without its hotspots
                app.logger.warning("Finding the parts in render %s failed: %s", render_id, exc)
                render.error = f"The picture is ready, but finding the parts in it failed. {describe_ai_error(exc)}"[:400]
        except Exception as exc:  # noqa: BLE001
            app.logger.exception("Service render %s failed", render_id)
            db.session.rollback()
            render = db.session.get(ServiceRender, render_id)
            render.status = "failed"
            render.error = f"The picture couldn't be made. {describe_ai_error(exc)}"[:400]
        render.finished_at = datetime.utcnow()
        db.session.commit()
        db.session.remove()


def render_view(render):
    if render.status == "working" and datetime.utcnow() - render.created_at > timedelta(minutes=RENDER_STALE_MINUTES):
        render.status, render.error = "failed", "It stopped before finishing (the web app restarted). Try again."
        db.session.commit()
    return {"id": render.id, "status": render.status, "error": render.error, "hotspots": render.hotspots,
            "image": url_for("static", filename="uploads/services/" + render.image_filename) if render.image_filename else "",
            "photo": url_for("static", filename="uploads/services/" + render.photo_filename),
            "parts": [part["name"] for part in render.parts]}


@app.route("/quoting/services/<int:service_id>/after", methods=["POST"])
@login_required
def start_service_render(service_id):
    """After the upgrade: upload a photo of what is there now; the AI draws it after this service, in the background."""
    check_csrf()
    service = db.get_or_404(Service, service_id)
    back = url_for("service_detail", service_id=service.id) + "#after"
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        flash("The AI isn't connected (no OpenAI key), so it can't draw the picture.", "error"); return redirect(back)
    photo = request.files.get("photo")
    if not photo or not photo.filename or os.path.splitext(photo.filename)[1].lower() not in RENDER_PICTURES:
        flash("Choose a photo (JPG, PNG or WEBP) of what is there now.", "error"); return redirect(back)
    if any(r.status == "working" for r in service.renders if datetime.utcnow() - r.created_at < timedelta(minutes=RENDER_STALE_MINUTES)):
        flash("A picture is already being made for this service. Wait for it to finish.", "error"); return redirect(back)
    folder = os.path.join(app.static_folder, "uploads", "services")
    os.makedirs(folder, exist_ok=True)
    stored = f"{secrets.token_hex(8)}-before-{secure_filename(photo.filename) or 'photo.jpg'}"
    photo.save(os.path.join(folder, stored))
    render = ServiceRender(service=service, photo_filename=stored, parts_json=json.dumps(render_parts(service)), created_by=current_user)
    db.session.add(render)
    db.session.commit()
    if app.config.get("QUOTE_SYNC"):
        _render_worker(render.id)
    else:
        threading.Thread(target=_render_worker, args=(render.id,), daemon=True).start()
    return redirect(url_for("service_detail", service_id=service.id, render=render.id) + "#after")


@app.route("/quoting/services/renders/<int:render_id>")
@login_required
def service_render_status(render_id):
    return jsonify(render_view(db.get_or_404(ServiceRender, render_id)))


def clean_drawing_spots(raw, keys):
    """{key: [{x, y}]} for this service's parts only, each mark inside the picture (% of its width and height)."""
    clean = {}
    for key, marks in (raw or {}).items() if isinstance(raw, dict) else []:
        if key not in keys or not isinstance(marks, list):
            continue
        kept = []
        for mark in marks[:SPOTS_PER_PART]:
            try:
                x, y = float(mark["x"]), float(mark["y"])
            except (KeyError, TypeError, ValueError):
                continue
            if 0 <= x <= 100 and 0 <= y <= 100:
                kept.append({"x": round(x, 2), "y": round(y, 2)})
        if kept:
            clean[key] = kept
    return clean


@app.route("/quoting/services/<int:service_id>/drawing-spots", methods=["POST"])
@login_required
def save_drawing_spots(service_id):
    """Mark parts on the drawing: where each of the service's parts is on its picture."""
    check_csrf()
    service = db.get_or_404(Service, service_id)
    if not service.drawing_is_picture:
        return jsonify({"ok": False, "error": "This service's drawing isn't a picture, so parts can't be marked on it."}), 400
    try:
        raw = json.loads(request.form.get("spots", "{}"))
    except ValueError:
        return jsonify({"ok": False, "error": "The marks couldn't be read. Reload the page and try again."}), 400
    keys = {item.spot_key for item in service.items}
    kept = {key: marks for key, marks in service.drawing_spots.items() if key not in keys}       # marks of parts no longer listed stay, unseen
    kept.update(clean_drawing_spots(raw, keys))
    service.drawing_spots_json = json.dumps(kept)
    db.session.commit()
    return jsonify({"ok": True, "spots": {key: marks for key, marks in kept.items() if key in keys}})


@app.route("/quoting/services/<int:service_id>/edit", methods=["GET", "POST"])
@login_required
def edit_service(service_id):
    service = db.get_or_404(Service, service_id)
    if request.method == "POST":
        check_csrf()
        error = populate_service_from_form(service)
        if error:
            flash(error, "error")
            return render_template("service_form.html", service=service, form=request.form, pricing_items=[], tool_catalog=ToolCatalog.query.filter_by(active=True).order_by(ToolCatalog.name).all()), 400
        db.session.commit()
        flash(f'Updated service "{service.name}".', "success")
        flash_sheet_additions()
        return redirect(url_for("service_detail", service_id=service.id))
    return render_template("service_form.html", service=service, form={}, pricing_items=[], tool_catalog=ToolCatalog.query.filter_by(active=True).order_by(ToolCatalog.name).all(),
                           picture_watch=ask_cooper_for_pictures([item.catalog_item for item in service.items if item.catalog_item]))


def _copy_service_file(filename):
    """A service file (drawing, step picture) copied under a new name, so the copy and the original never share one.
    Returns the new name, or None when the file is not there."""
    if not filename:
        return None
    folder = os.path.join(app.static_folder, "uploads", "services")
    source = os.path.join(folder, filename)
    if not os.path.isfile(source):
        return None
    rest = filename.split("-", 1)[1] if re.match(r"^[0-9a-f]{16}-", filename) else filename
    new_name = f"{secrets.token_hex(8)}-{rest}"
    shutil.copy2(source, os.path.join(folder, new_name))
    return new_name


def copy_name(name):
    """'<name> (copy)', or '(copy 2)', '(copy 3)' … until no service has that name."""
    taken = {canonical_item_name(s.name) for s in Service.query.with_entities(Service.name).all()}
    base = re.sub(r"\s*\(copy(?: \d+)?\)$", "", name).strip()
    for n in range(1, 500):
        candidate = f"{base} (copy)" if n == 1 else f"{base} (copy {n})"
        if canonical_item_name(candidate) not in taken:
            return candidate[:160]
    return f"{base} (copy {secrets.token_hex(2)})"[:160]


@app.route("/quoting/services/<int:service_id>/duplicate", methods=["POST"])
@login_required
def duplicate_service(service_id):
    """Duplicate: a new service with everything the original has (details, labor, materials with their Pricing Sheet links
    and quantities, tools, step-by-step instructions, the drawing and where the parts are marked on it), its own copies of
    the pictures, ready to rename and change what's different (overhead / underground). The "after" pictures stay with the
    original: they show its parts."""
    check_csrf()
    source = db.get_or_404(Service, service_id)
    copy = copy_service(source, copy_name(source.name))
    db.session.commit()
    flash(f'Made "{copy.name}" from "{source.name}": rename it and change what\'s different. The original is unchanged.', "success")
    return redirect(url_for("edit_service", service_id=copy.id))


def copy_service(source, name):
    """A new Service with everything the source has (not its options group): details, labor, materials with their Pricing Sheet links,
    tools, steps, the drawing and its marks, its own copies of the pictures."""
    copy = Service(name=name, category=source.category, description=source.description,
                   example_quantity=source.example_quantity, estimated_labor_hours=source.estimated_labor_hours,
                   use_calculated_labor=bool(source.use_calculated_labor),
                   has_steps=source.has_steps, drawing_filename=_copy_service_file(source.drawing_filename),
                   drawing_spots_json=source.drawing_spots_json if source.drawing_filename else "", info_json=source.info_json or "", markets=source.markets or "both",
                   client_lines_json=source.client_lines_json or "")
    db.session.add(copy)
    for item in source.items:
        row = ServiceItem(name=item.name, quantity=item.quantity, unit=item.unit, unit_price=item.unit_price, notes=item.notes, position=item.position)
        if item.pricing_link:
            row.pricing_link = ServiceItemPricingLink(price_item_id=item.pricing_link.price_item_id)
        copy.items.append(row)
    for tool in source.tools:
        copy.tools.append(ServiceTool(tool_id=tool.tool_id, name=tool.name, tool_type=tool.tool_type, rental_cost=tool.rental_cost,
                                      notes=tool.notes, is_critical=tool.is_critical, position=tool.position))
    for step in source.steps:
        copy.steps.append(ServiceStep(position=step.position, title=step.title, body=step.body, image_filename=_copy_service_file(step.image_filename)))
    db.session.flush()
    return copy


def unique_service_name(name):
    taken = {canonical_item_name(s.name) for s in Service.query.with_entities(Service.name).all()}
    name = name.strip()[:160]
    if canonical_item_name(name) not in taken:
        return name
    return copy_name(name)


@app.route("/quoting/services/<int:service_id>/new-option", methods=["POST"])
@login_required
def new_service_option(service_id):
    """＋ New option: a copy of this option (its parts, labor, tools, steps, drawing) in the same Service, one step more premium (sort + 10),
    ready to change the parts that differ. The first time, this Service becomes the group's first option."""
    check_csrf()
    source = db.get_or_404(Service, service_id)
    if not source.option_group_id:
        source.option_group_id = source.id
        source.option_name = source.option_name or "Standard"
    group = service_options(source)
    sort = min(max(s.option_sort or 0 for s in group) + 10, OPTION_SORT_MAX)
    label = " ".join(request.form.get("option_name", "").split())[:OPTION_NAME_MAX] or f"Option {sort}"
    if any(option_label(s).casefold() == label.casefold() for s in group):
        flash(f'This service already has an option called "{label}". Pick another name.', "error")
        return redirect(url_for("service_detail", service_id=source.id) + "#options")
    base = re.sub(r"\s+[—-]\s+" + re.escape(option_label(source)) + r"$", "", source.name).strip() or source.name
    copy = copy_service(source, unique_service_name(f"{base} — {label}"))
    copy.option_group_id, copy.option_name, copy.option_sort = source.option_group_id, label, sort
    db.session.commit()
    flash(f'Made the option "{label}" (sort {sort}) from {option_label(source)}: change the parts that differ.', "success")
    return redirect(url_for("edit_service", service_id=copy.id))


@app.route("/quoting/services/<int:service_id>/leave-options", methods=["POST"])
@login_required
def leave_service_options(service_id):
    """Take this Service out of its options: it stays as a Service of its own (nothing is deleted)."""
    check_csrf()
    service = db.get_or_404(Service, service_id)
    group = [s for s in service_options(service) if s.id != service.id]
    service.option_group_id = None
    if len(group) == 1:
        group[0].option_group_id = None
    db.session.commit()
    flash(f"{service.name} is a Service of its own again.", "success")
    return redirect(url_for("service_detail", service_id=service.id))


@app.route("/quotes/lines/<int:line_id>/option", methods=["POST"])
@login_required
def swap_line_option(line_id):
    """Swap a Service line on a draft quote to another option of the same Service (Standard -> Premium): priced from that option.
    Changes made to the old option's parts for this quote go with it."""
    check_csrf()
    line = db.get_or_404(QuoteOptionService, line_id)
    quote = line.option.quote
    back = url_for("quote_assistant", job_id=quote.job_id) + f"#line-{line.id}"
    raw = str(request.form.get("service_id", ""))
    target = db.session.get(Service, int(raw)) if raw.isdigit() else None
    if quote.status != "draft" or not line.service:
        flash("Only a Service on a draft quote can be swapped.", "error")
        return redirect(back)
    if target is None or not line.service.option_group_id or target.option_group_id != line.service.option_group_id:
        flash("Pick one of this Service's options.", "error")
        return redirect(back)
    if not service_fits(target, quote):
        flash(f"{target.name} is a {target.markets} Service: this is a {market_of(quote)} quote.", "error")
        return redirect(back)
    if target.id == line.service_id:
        return redirect(back)
    _swap_line_to(line, target)
    db.session.commit()
    flash(f"{line.option.tier} now has {target.name} ({option_label(target)}): ${line.total:,.2f} for this line.", "success")
    return redirect(back)


# ---------------- Generator sizes on a Service (1.75.0) ----------------
# The user, Dec 11, 2026: "if the service is generator related to be able to change or swap materials from 14kw to 20kw to 26kw".
# A generator Service's size-specific parts are the ones whose name carries the size (20 kW, 20kW, 20RCA) and the breaker sized for that
# generator (Kohler's own breaker per size, generators.MODEL_BY_KEY). Changing the size looks each of them up on the Pricing Sheet under the
# new size's name; a part with no match is kept as it is and named, so the office changes it by hand. Nothing is guessed or made up.

GENERATOR_KW = (14, 20, 26)
KW_TOKEN = re.compile(r"(?<![\d.])(\d{1,2})(\s*-?\s*)(kw)\b", re.I)
RCA_TOKEN = re.compile(r"\b(\d{2})(rcal?a?)\b", re.I)
AMP_TOKEN = re.compile(r"(?<![\d.])(\d{2,3})(\s*-?\s*)(amps?|a)\b", re.I)


def generator_breaker(kw):
    row = gen.MODEL_BY_KEY.get(f"kohler-{kw}rca")
    return row["breaker"] if row else None


def name_kw(name):
    """The generator size a part's name carries (20 kW, 20kW, 20RCA), else None."""
    for pattern in (KW_TOKEN, RCA_TOKEN):
        found = pattern.search(name or "")
        if found:
            return int(found.group(1))
    return None


def rows_kw(names):
    """The size of a list of part names: the first one that says it."""
    return next((kw for kw in (name_kw(n) for n in names) if kw), None)


def is_generator_service(service):
    """A Service whose parts say a generator size (20 kW, 20RCA), or that has a size option: only these get the size switch (a maintenance
    plan or a Service without sized parts has nothing to swap)."""
    if service is None:
        return False
    return bool(rows_kw(i.current_name for i in service.items)) or any(
        name_kw(o.option_name) for o in service_options(service) if o.option_group_id)


def resize_name(name, kw, amps_from=None, amps_to=None):
    new = KW_TOKEN.sub(lambda m: f"{kw}{m.group(2)}{m.group(3)}", name)
    new = RCA_TOKEN.sub(lambda m: f"{kw}{m.group(2)}", new)
    if amps_from and amps_to and "breaker" in name.casefold():
        new = AMP_TOKEN.sub(lambda m: f"{amps_to}{m.group(2)}{m.group(3)}" if int(m.group(1)) == amps_from else m.group(0), new)
    return new


def sheet_item_named(name):
    """The active Pricing Sheet item with exactly this name (spacing, case and punctuation aside), else None."""
    key = canonical_item_name(name)
    numbers = re.findall(r"\d+", name)
    query = PriceItem.query.filter(PriceItem.active.is_(True))
    for number in numbers[:2]:
        query = query.filter(PriceItem.name.ilike(f"%{number}%"))
    matches = [item for item in query.limit(400).all() if canonical_item_name(item.name) == key]
    return min(matches, key=lambda item: (item.category == UNCONFIRMED, item.id)) if matches else None


def resize_plan(names, kw):
    """For each part name: (old name, the new size's Pricing Sheet item or None, the name looked for); None for a part the size doesn't touch."""
    now = rows_kw(names)
    amps_from, amps_to = generator_breaker(now), generator_breaker(kw)
    plan = []
    for name in names:
        wanted = resize_name(name, kw, amps_from, amps_to)
        plan.append(None if canonical_item_name(wanted) == canonical_item_name(name) else (name, sheet_item_named(wanted), wanted))
    return plan


def size_option(service, kw):
    """The option of this Service that is that size (its option name or its name says so), else None."""
    return next((o for o in service_options(service) if o.option_group_id and (name_kw(o.option_name) or name_kw(o.name)) == kw), None)


def _swap_line_to(line, target):
    """A Service line on a draft quote becomes another option of its Service, priced from it (this quote's part changes go)."""
    quote = line.option.quote
    was = line.service_name
    line.parts.clear()
    line.labor_typed_hours = None                      # another option: its own time
    line.service, line.service_name, line.example_quantity = target, target.name, target.example_quantity
    reprice_service_line(line)
    line.manually_edited = True
    db.session.flush()
    quote.messages.append(QuoteMessage(role="assistant", content=f"Swapped {was} for {target.name} in {line.option.tier}."))
    for said in put_options_in_price_order(quote):
        quote.messages.append(QuoteMessage(role="assistant", content=said))


@app.route("/quotes/lines/<int:line_id>/generator-size", methods=["POST"])
@login_required
def resize_line_generator(line_id):
    """Generator size on a draft quote's generator Service line: the Service's option of that size when it has one, else this quote's
    size-specific parts swapped to the new size's Pricing Sheet items (the rest of the parts stay)."""
    check_csrf()
    line = db.get_or_404(QuoteOptionService, line_id)
    quote = line.option.quote
    back = url_for("quote_assistant", job_id=quote.job_id) + f"#line-{line.id}"
    kw = request.form.get("kw", type=int)
    if quote.status != "draft" or not line.service or not is_generator_service(line.service):
        flash("Only a generator Service on a draft quote changes size.", "error")
        return redirect(back)
    if kw not in GENERATOR_KW:
        flash("Pick 14, 20 or 26 kW.", "error")
        return redirect(back)
    option = size_option(line.service, kw)
    if option is not None and service_fits(option, quote):
        if option.id != line.service_id:
            _swap_line_to(line, option)
        db.session.commit()
        flash(f"{line.option.tier} now has {option.name}: ${line.total:,.2f} for this line.", "success")
        return redirect(back)
    rows = line.part_rows
    plan = resize_plan([r["name"] for r in rows], kw)
    if not any(plan):
        flash(f"None of {line.service_name}'s parts says its size, so nothing was swapped. Change the parts by hand below.", "error")
        return redirect(back)
    parts, swapped, missing = [], [], []
    for row, change in zip(rows, plan):
        item = change[1] if change else None
        if change and item is None:
            missing.append(f"{change[0]} (looked for “{change[2]}”)")
        if item is not None:
            swapped.append(f"{change[0]} → {item.name}")
            old_item = db.session.get(PriceItem, row["item_id"]) if row["item_id"] else None
            parts.append(QuoteLinePart(price_item=item, name=item.name[:180], unit=(item.unit or "ea")[:40], quantity=row["qty"], base_quantity=row["base"],
                                       unit_price=item.price or 0, labor_hours=item.labor_hours_per_unit or (old_item.labor_hours_per_unit if old_item else 0) or 0,
                                       position=len(parts)))
        else:
            old_item = db.session.get(PriceItem, row["item_id"]) if row["item_id"] else None
            parts.append(QuoteLinePart(price_item=old_item, name=row["name"][:180], unit=(row["unit"] or "ea")[:40], quantity=row["qty"],
                                       base_quantity=row["base"], unit_price=row["price"] or 0,
                                       labor_hours=old_item.labor_hours_per_unit if old_item else 0, position=len(parts)))
    if not swapped:
        flash(f"No {kw} kW parts are on the Pricing Sheet for: {'; '.join(missing)}. Nothing was changed: add them to the Pricing Sheet or change them by hand.", "error")
        return redirect(back)
    line.parts.clear()
    db.session.flush()
    for part in parts:
        line.parts.append(part)
    reprice_service_line(line)
    line.manually_edited = True
    db.session.flush()
    quote.messages.append(QuoteMessage(role="assistant", content=f"{line.service_name} in {line.option.tier} sized to {kw} kW: " + "; ".join(swapped)
                                       + (f". Not found for {kw} kW, kept as they were: {'; '.join(missing)}." if missing else ".")))
    for said in put_options_in_price_order(quote):
        quote.messages.append(QuoteMessage(role="assistant", content=said))
    db.session.commit()
    flash(f"Sized to {kw} kW: {len(swapped)} part{'s' if len(swapped) != 1 else ''} swapped (${line.total:,.2f} for this line)."
          + (f" Not on the Pricing Sheet for {kw} kW, kept as they were: {'; '.join(missing)}." if missing else ""), "success" if not missing else "error")
    return redirect(back)


@app.route("/quoting/services/<int:service_id>/generator-size", methods=["POST"])
@login_required
def make_generator_size(service_id):
    """Make the 14 / 20 / 26 kW size of a generator Service as one of its options: a copy whose size-specific parts are the new size's
    Pricing Sheet items. Sizes sort by kW (140, 200, 260), so the bigger generator is the more premium option."""
    check_csrf()
    source = db.get_or_404(Service, service_id)
    kw = request.form.get("kw", type=int)
    back = url_for("service_detail", service_id=source.id) + "#options"
    if not is_generator_service(source) or kw not in GENERATOR_KW:
        flash("Pick 14, 20 or 26 kW on a generator Service.", "error")
        return redirect(back)
    existing = size_option(source, kw)
    if existing is not None:
        flash(f"This service already has the {kw} kW size: {existing.name}.", "error")
        return redirect(url_for("service_detail", service_id=existing.id))
    names = [i.current_name for i in source.items]
    plan = resize_plan(names, kw)
    if not any(plan):
        flash("None of this service's parts says its size (like “20 kW” or “20RCA”), so there is nothing to swap. Use ＋ New option and change the parts by hand.", "error")
        return redirect(back)
    now = rows_kw(names)
    if not source.option_group_id:
        source.option_group_id = source.id
        if now:
            source.option_name, source.option_sort = source.option_name or f"{now} kW", now * 10
        else:
            source.option_name = source.option_name or "Standard"
    label = f"{kw} kW"
    base = source.name
    if now:
        base = resize_name(source.name, kw) if name_kw(source.name) else source.name
    copy = copy_service(source, unique_service_name(base if base != source.name else f"{source.name} — {label}"))
    copy.option_group_id, copy.option_name, copy.option_sort = source.option_group_id, label, min(kw * 10, OPTION_SORT_MAX)
    swapped, missing = [], []
    for item, change in zip(copy.items, plan):
        if not change:
            continue
        found = change[1]
        if found is None:
            missing.append(change[0])
            continue
        swapped.append(f"{change[0]} → {found.name}")
        item.name, item.unit, item.unit_price = found.name[:180], (found.unit or "ea")[:40], found.price or 0
        if item.pricing_link:
            item.pricing_link.price_item_id = found.id
        else:
            item.pricing_link = ServiceItemPricingLink(price_item_id=found.id)
    db.session.commit()
    flash(f"Made the {label} size: {len(swapped)} part{'s' if len(swapped) != 1 else ''} swapped."
          + (f" Not on the Pricing Sheet for {label}, still the old size, change by hand: {'; '.join(missing)}." if missing else ""),
          "success" if not missing else "error")
    return redirect(url_for("edit_service", service_id=copy.id))


@app.route("/quoting/services/<int:service_id>/delete", methods=["POST"])
@login_required
def delete_service(service_id):
    check_csrf()
    service = db.get_or_404(Service, service_id)
    name = service.name
    QuoteOptionService.query.filter_by(service_id=service.id).update({"service_id": None})
    db.session.delete(service)
    db.session.commit()
    flash(f'Deleted service "{name}".', "success")
    return redirect(url_for("services"))


# ---------------- AI quote builder ----------------

@app.route("/quoting/generate")
@login_required
def generate_quote():
    search = request.args.get("q", "").strip()
    query = Job.query.join(Client).filter(~Job.status.in_(["completed", "declined"]), Job.archived_at.is_(None)).options(db.selectinload(Job.quotes), db.selectinload(Job.material_order))
    if search:
        like = f"%{search}%"
        terms = [Job.title.ilike(like), Job.description.ilike(like), Client.first_name.ilike(like), Client.last_name.ilike(like),
                 Client.company_name.ilike(like), Job.address_line1.ilike(like), Job.city.ilike(like)]
        if search.lstrip("#").isdigit():
            terms.append(Job.job_number == int(search.lstrip("#")))
        query = query.filter(db.or_(*terms))
    job_list = [job for job in query.order_by(Job.updated_at.desc()).all() if job.bucket == "in_works"]   # only jobs before a quote
    return render_template("quote_job_select.html", jobs=job_list, search=search, quick_quotes=QuickQuote.query.filter_by(assigned_job_id=None).order_by(QuickQuote.created_at.desc()).all())


@app.route("/quoting/quick", methods=["POST"])
@login_required
def create_quick_quote():
    check_csrf(); description = request.form.get("description", "").strip()
    if not description:
        flash("Describe the work before saving the quick quote.", "error"); return redirect(url_for("generate_quote"))
    option_count = clean_option_count(request.form.get("option_count"), 6)
    lead = QuickQuote(client_name=request.form.get("client_name", "").strip(), phone=request.form.get("phone", "").strip(), email=request.form.get("email", "").strip(), address=request.form.get("address", "").strip(), description=description, created_by=current_user, option_count=option_count)
    db.session.add(lead)
    if os.environ.get("OPENAI_API_KEY"):
        lead.ai_message = "Caden is building the options in the background; they're ready when you assign a job."
        db.session.commit()
        if app.config.get("QUOTE_SYNC"):
            _quick_quote_worker(lead.id)
        else:
            threading.Thread(target=_quick_quote_worker, args=(lead.id,), daemon=True).start()
    else:
        lead.ai_message = "Saved successfully. Options will generate when the AI connection is available."
        db.session.commit()
    flash("Quick quote saved and staged for job assignment.", "success")
    return redirect(url_for("generate_quote"))


def _quick_quote_worker(lead_id):
    """A quick quote's options, built in the background (never inside the page's request, which would time out)."""
    with app.app_context():
        try:
            lead = db.session.get(QuickQuote, lead_id)
            shim_job = type("QuickJob", (), {"id": None, "title": f"Quick quote — {lead.client_name or 'unassigned'}", "description": lead.description, "job_address": lead.address})()
            shim_message = type("QuickMessage", (), {"role": "user", "content": lead.description})()
            shim_quote = type("QuickConversation", (), {"messages": [shim_message], "option_count": lead.option_count})()
            result = build_ai_quote_response(shim_job, shim_quote)
            lead = db.session.get(QuickQuote, lead_id)
            lead.ai_result_json = json.dumps(result); lead.ai_message = result.get("message", "")
            db.session.commit()
        except Exception:  # noqa: BLE001
            app.logger.exception("Quick quote generation failed")
            db.session.rollback()
            lead = db.session.get(QuickQuote, lead_id)
            if lead is not None:
                lead.ai_message = "Saved successfully. Caden will generate the options after job assignment."
                db.session.commit()
        finally:
            db.session.remove()


@app.route("/quoting/quick/<int:quick_id>/assign", methods=["POST"])
@login_required
def assign_quick_quote(quick_id):
    check_csrf(); lead = db.get_or_404(QuickQuote, quick_id); job = db.session.get(Job, request.form.get("job_id", type=int))
    if not job: flash("Select a valid job.", "error"); return redirect(url_for("generate_quote"))
    lead.assigned_job = job
    if lead.description and lead.description not in job.description: job.description = (job.description + "\n\n" + lead.description).strip()
    draft = Quote.query.filter_by(job_id=job.id, status="draft", created_by_user_id=current_user.id).order_by(Quote.created_at.desc()).first()
    if draft is None:
        draft = Quote(job=job, created_by=current_user, revision=next_revision(job), title=f"{job.title} — Service Options", option_count=lead.option_count)
        db.session.add(draft)
    elif not draft.options:
        draft.option_count = lead.option_count
    draft.messages.append(QuoteMessage(role="user", content=lead.description))
    result = lead.ai_result
    if result.get("ready") and len(result.get("options", [])) == draft.option_count:
        notes, line_suggestions = apply_ai_quote_options(draft, result["options"]); remember_pricing_suggestions(draft, result.get("pricing_needed"), line_suggestions); after_caden_build(draft, result); draft.title = plain_terms(result.get("quote_title")) or draft.title; draft.introduction = plain_terms(result.get("introduction", ""))
        if not draft.ai_snapshot_json: draft.ai_snapshot_json = serialize_quote_snapshot(draft)
        draft.messages.append(QuoteMessage(role="assistant", content=lead.ai_message or f"I prepared {draft.option_count} options from the quick quote."))
    db.session.commit(); flash("Quick quote assigned to the job with its draft preserved.", "success")
    return redirect(url_for("quote_assistant", job_id=job.id))


def quote_has_work(quote):
    """A version anyone worked on: confirmed, or a draft with options or something the office said to Caden."""
    return quote.status != "draft" or bool(quote.options) or any(m.role == "user" for m in quote.messages)


def next_revision(job):
    """1.89.0: the next version number on a job, above every version it has (a count could give two versions one number)."""
    return (db.session.query(db.func.max(Quote.revision)).filter(Quote.job_id == job.id).scalar() or 0) + 1


def newest_version(quote):
    """1.89.0: the job's newest version with work in it when it is newer than this one, else None."""
    newer = (Quote.query.filter(Quote.job_id == quote.job_id, Quote.id != quote.id, Quote.revision > quote.revision)
             .order_by(Quote.revision.desc(), Quote.id.desc()).all())
    return next((q for q in newer if quote_has_work(q)), None)


app.jinja_env.globals.update(newest_version=newest_version, next_revision=next_revision)
app.jinja_env.tests["quote_has_work"] = quote_has_work


def copy_quote_version(source):
    """1.89.0 (the user, Dec 12, 2026: "start a second version of the quote, or third etc ... any new version of a quote does not edit or
    alter anything of an old quote from that job"): a new draft with everything the source has (its settings, proposal, options, their lines
    and parts, its bid documents' rows), numbered next. The source is only read."""
    skip = {"id", "job_id", "created_by_user_id", "status", "revision", "created_at", "confirmed_at", "tax_rate_snapshot", "ai_working_since",
            "ai_heartbeat", "ai_run", "ai_stage", "from_quote_id"}
    values = {c.key: getattr(source, c.key) for c in Quote.__mapper__.column_attrs if c.key not in skip}
    quote = Quote(job=source.job, created_by=current_user, status="draft", revision=next_revision(source.job), from_quote_id=source.id, **values)
    db.session.add(quote)
    for option in sorted(source.options, key=lambda o: o.position):
        copy = _copy_row(option, quote_id=None)
        for line in option.lines:
            new_line = _copy_row(line, option_id=None)
            for part in line.parts:
                new_line.parts.append(_copy_row(part, line_id=None))
            copy.lines.append(new_line)
        quote.options.append(copy)
    for document in source.documents:
        quote.documents.append(_copy_row(document, quote_id=None))
    quote.messages.append(QuoteMessage(role="assistant", content=f"Quote version {quote.revision}, started from version {source.revision}. "
                                       f"Change anything here: version {source.revision} stays exactly as it is."))
    return quote


def draft_quote_for(job):
    """This person's draft quote on the job, made (with Caden's greeting) when there is none."""
    quote = Quote.query.filter_by(job_id=job.id, status="draft", created_by_user_id=current_user.id).order_by(Quote.created_at.desc()).first()
    if quote is None:
        quote = Quote(job=job, created_by=current_user, revision=next_revision(job), title=f"{job.title} — Service Options")
        if job.kind in JOB_KINDS:                          # 1.90.0: the job says which; the setup popup opens on it
            quote.kind = job.kind
            if job.kind == "commercial":
                quote.option_count = 1
        quote.messages.append(QuoteMessage(role="assistant", content="Tell me what the client wants done. I’ll make reasonable assumptions and build the selected options. I’ll only ask one short question when the answer would materially change the safety or scope."))
        db.session.add(quote)
        if job.status == "new_request":
            job.status = "working_quote"
        db.session.commit()

    return quote


def send_quote_message(job, quote, message):
    """One message from the office to Caden on a draft quote, and Caden's reply (options when ready). Never raises."""
    quote.messages.append(QuoteMessage(role="user", content=message))
    db.session.commit()
    answer_quote_message(job, quote)


# ---------------- Caden in the background ----------------
# Building a quote can take minutes (several AI calls on a big Pricing Sheet), longer than PythonAnywhere lets a page wait,
# so the page comes back at once and Caden works in a thread; the page shows "working" and reloads when he is done.
CADEN_STALE_MINUTES = 20


CADEN_QUIET_MINUTES = 6          # Caden reports in before every AI step (each at most 2 minutes) and during long searches: this long silent, he has stopped
CADEN_BEAT_EVERY = 15            # seconds: a beat is written at most this often
CADEN_BEAT = threading.local()


def caden_beat():
    """Caden is still working: a quick write of the time on his quote, on its own connection (nothing of his is held)."""
    quote_id = getattr(CADEN_BEAT, "quote_id", None)
    if not quote_id:
        return
    now = time.monotonic()
    if now - getattr(CADEN_BEAT, "last", 0.0) < CADEN_BEAT_EVERY:
        return
    CADEN_BEAT.last = now
    side_write("UPDATE quote SET ai_heartbeat = :t WHERE id = :i AND ai_working_since IS NOT NULL", {"t": datetime.utcnow(), "i": quote_id})


SIDE_WRITE_WAIT_MS = 2000        # a heartbeat or stage line waits at most this long for the database, never the full 30 s


def session_is_writing():
    """True while this thread's session holds SQLite's write lock (it has flushed and not committed yet)."""
    try:
        session = db.session()                      # this thread's (this app context's) session
        if not session.in_transaction():
            return False
        raw = session.connection().connection.dbapi_connection
        return bool(getattr(raw, "in_transaction", False))
    except Exception:  # noqa: BLE001
        return False


def side_write(sql, params):
    """A small write on its own connection (Caden's heartbeat and stage). Skipped while this thread's own session holds the
    write lock: a second connection could only wait for it, and waiting 30 s a beat kept the database locked for everyone
    (pages that save failed with 500s while a quote was being built). Never raises, never waits long."""
    if session_is_writing():
        return False
    try:
        with db.engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA busy_timeout = %d" % SIDE_WRITE_WAIT_MS)
            try:
                conn.execute(text(sql), params)
            finally:
                conn.exec_driver_sql("PRAGMA busy_timeout = 30000")
        return True
    except Exception:  # noqa: BLE001 — a missed beat never stops a quote
        app.logger.warning("Caden's heartbeat or stage could not be written just now")
        return False


def caden_stage(words):
    """What Caden is doing now, for the live view (and a heartbeat). Never raises, never holds anything."""
    quote_id = getattr(CADEN_BEAT, "quote_id", None)
    if not quote_id:
        return
    side_write("UPDATE quote SET ai_stage = :s, ai_heartbeat = :t WHERE id = :i AND ai_working_since IS NOT NULL",
               {"s": str(words)[:200], "t": datetime.utcnow(), "i": quote_id})


def caden_busy(quote):
    """True while Caden is building this quote. A run that went quiet (the web app restarted under it, for example while an
    update was deployed) is ended and said: after CADEN_QUIET_MINUTES without a heartbeat, or CADEN_STALE_MINUTES in all."""
    if not quote.ai_working_since:
        return False
    last = max(quote.ai_working_since, quote.ai_heartbeat or quote.ai_working_since)
    now = datetime.utcnow()
    if now - last > timedelta(minutes=CADEN_QUIET_MINUTES) or now - quote.ai_working_since > timedelta(minutes=CADEN_STALE_MINUTES):
        quote.ai_working_since = None
        quote.messages.append(QuoteMessage(role="assistant", content=f"I haven't checked in for {CADEN_QUIET_MINUTES} minutes, so I may have stopped "
                                           "(for example if the web app restarted). If your options don't show up in the next few minutes, send your "
                                           "message again; your conversation and draft are saved."))
        db.session.commit()
        return False
    return True


def retire_caden_run(quote):
    """The build that is running (if any) may no longer write anything to this quote. Never commits."""
    quote.ai_run = secrets.token_hex(8)
    quote.ai_working_since = None
    quote.ai_heartbeat = None


def caden_run_current(quote_id, run):
    """Is this build still the one allowed to write (no newer build, no option-count change, no Stop waiting)?"""
    row = db.session.query(Quote.ai_run).filter(Quote.id == quote_id).first()
    return bool(row and run and row[0] == run)


def start_caden(quote, work):
    """Run work(job, quote) in the background for this quote (or right away when QUOTE_SYNC is set, as in tests). The build
    gets its own token: if anything retires it before it finishes, its answer is thrown away instead of written."""
    quote.ai_working_since = datetime.utcnow()
    quote.ai_heartbeat = quote.ai_working_since
    quote.ai_run = secrets.token_hex(8)
    quote.ai_stage = "Starting"
    run = quote.ai_run
    db.session.commit()
    if app.config.get("QUOTE_SYNC"):
        _caden_worker(quote.id, work, run)
        return
    threading.Thread(target=_caden_worker, args=(quote.id, work, run), daemon=True).start()


def check_caden_run(quote):
    """Raise CadenRetired when this build was retired while it worked; else make sure the quote is read fresh (its option
    count included) before anything is written."""
    run = getattr(CADEN_BEAT, "run", "")
    if run and not caden_run_current(quote.id, run):
        raise CadenRetired()
    db.session.refresh(quote)
    if run and quote.ai_run != run:
        raise CadenRetired()


class CadenRetired(Exception):
    """This build was retired while it worked (a newer build, a new option count, Stop waiting): nothing is written."""


def _caden_worker(quote_id, work, run=""):
    CADEN_BEAT.quote_id = quote_id
    CADEN_BEAT.run = run
    with app.app_context():
        try:
            quote = db.session.get(Quote, quote_id)
            work(quote.job, quote)
        except CadenRetired:
            db.session.rollback()
            app.logger.warning("A retired quote build finished; its answer was not written (quote %s)", quote_id)
        except Exception as exc:  # noqa: BLE001 — Caden never takes the web worker down
            app.logger.exception("Caden's background work failed")
            db.session.rollback()
            quote = db.session.get(Quote, quote_id)
            quote.messages.append(QuoteMessage(role="assistant", content=f"Something went wrong while I was building the options, so nothing changed. "
                                               f"{describe_ai_error(exc)} Send your message again."))
        finally:
            quote = db.session.get(Quote, quote_id)
            if quote is not None and (not run or quote.ai_run == run):     # a retired build never clears a newer build's wait
                quote.ai_working_since = None
                quote.ai_heartbeat = None
                db.session.commit()
            db.session.remove()
            CADEN_BEAT.quote_id = None
            CADEN_BEAT.run = ""


def answer_quote_message(job, quote):
    """Caden answers the newest message on the quote: questions, or the options when ready. Never raises."""
    if not os.environ.get("OPENAI_API_KEY"):
        quote.messages.append(QuoteMessage(role="assistant", content="The OpenAI API key has not been connected yet. Add it on PythonAnywhere, reload the app, and send this message again."))
        db.session.commit()
    else:
        try:
            result = build_ai_quote_response(job, quote)
            check_caden_run(quote)
            assistant_message = result.get("message", "I reviewed the request.").strip()
            questions = [q.strip() for q in result.get("questions", []) if q.strip()]
            if not result.get("ready"):
                if questions:
                    assistant_message += "\n\n" + "\n".join(f"{number}. {question}" for number, question in enumerate(questions, 1))
                else:
                    assistant_message = "Tell me a little more about the work, or say \"go ahead\" and I'll build the options with stated assumptions."
            quote.messages.append(QuoteMessage(role="assistant", content=assistant_message))
            if result.get("ready"):
                notes, line_suggestions = apply_ai_quote_options(quote, result.get("options", []))
                remember_pricing_suggestions(quote, result.get("pricing_needed"), line_suggestions)
                after_caden_build(quote, result)
                db.session.flush()
                if not quote.ai_snapshot_json:
                    quote.ai_snapshot_json = serialize_quote_snapshot(quote)
                summary = quote_ready_summary(quote, notes)
                if summary:
                    quote.messages.append(QuoteMessage(role="assistant", content=summary))
                quote.title = plain_terms(result.get("quote_title", "")) or f"{job.title} — Service Options"
                if not quote.proposal_saved_at:            # 1.66.0: a proposal a person saved is never rewritten by a build
                    quote.introduction = plain_terms(result.get("introduction", ""))
            db.session.commit()
        except CadenRetired:
            raise
        except Exception as exc:
            app.logger.exception("Quote assistant failed")
            quote.messages.append(QuoteMessage(role="assistant", content=f"I couldn’t reach the AI service just now, so nothing changed. {describe_ai_error(exc)} Send your message again in a moment; your conversation and draft are saved."))
            db.session.commit()


@app.route("/quoting/generate/<int:job_id>", methods=["GET", "POST"])
@login_required
def quote_assistant(job_id):
    job = db.get_or_404(Job, job_id)
    quote = draft_quote_for(job)

    if quote.travel_destination_snapshot != job.job_address or not quote.travel_origin_snapshot:
        try:
            refresh_quote_travel(quote)
            db.session.commit()
        except Exception:
            db.session.commit()

    if request.method == "POST":
        check_csrf()
        try:
            refresh_quote_travel(quote)
            db.session.commit()
        except Exception as exc:
            db.session.commit()
            flash(f"Travel pricing could not be calculated: {' '.join(str(exc).split())}", "error")
            return redirect(url_for("quote_assistant", job_id=job.id))
        if quote_needs_setup(quote):
            flash(SETUP_FIRST, "error")
            return redirect(url_for("quote_assistant", job_id=job.id))
        message = request.form.get("message", "").strip()
        if not message:
            flash("Enter a message for the quote assistant.", "error")
            return redirect(url_for("quote_assistant", job_id=job.id))
        if caden_busy(quote):
            flash("Caden is still building the options. Wait for him to finish, then send your message.", "error")
            return redirect(url_for("quote_assistant", job_id=job.id))
        room_note = ""
        if request.form.get("lighting"):
            found, room_note = set_lighting_room_from_words(quote, [message] + [m.content for m in reversed(quote.messages) if m.role == "user"] + [job.description])
            if not found:
                quote.messages.append(QuoteMessage(role="user", content=message))
                quote.messages.append(QuoteMessage(role="assistant", content="To lay out the lights I need the room's size: length × width and the ceiling height, "
                                                   "for example \"kitchen 14x12, 9 ft ceiling\" or \"18 ft round sunroom, 9 ft ceiling\". Send it with Lighting layout ticked."))
                db.session.commit()
                return redirect(url_for("quote_assistant", job_id=job.id))
        elif quote.lighting_json:
            quote.lighting_json = ""                  # unticked: not a lighting quote any more
            for option in quote.options:
                option.lighting_json = ""
            db.session.commit()
        quote.messages.append(QuoteMessage(role="user", content=message))
        if room_note:
            quote.messages.append(QuoteMessage(role="assistant", content=room_note))
        db.session.commit()
        start_caden(quote, answer_quote_message)
        return redirect(url_for("quote_assistant", job_id=job.id) + "#caden")

    missing_groups = build_missing_quote_groups(quote, seconds=MATCHES_PAGE_SECONDS) if quote.options else []
    pricing_rows = pricing_needed_rows(quote, missing_groups) if quote.options else []
    shown = {c["id"] for row in pricing_rows for c in row["candidates"] if not c["image"]}
    shown |= {line.price_item_id for option in quote.options for line in option.lines if line.price_item_id and line.price_item and not line.price_item.image_path}
    picture_watch = ask_cooper_for_pictures(PriceItem.query.filter(PriceItem.id.in_(shown)).all()) if shown else ""
    return render_template("quote_assistant.html", job=job, quote=quote, api_ready=bool(os.environ.get("OPENAI_API_KEY")), missing_groups=missing_groups,
                           web_prices=quote_web_prices(quote),
                           caden_working=caden_busy(quote), picture_watch=picture_watch, zero_labor=zero_labor_items(quote),
                           pricing_rows=pricing_rows,
                           lighting_room=quote.lighting_room, lighting_types=lighting.ROOM_TYPES, lighting_fields=lighting.FIELDS, lighting_shapes=lighting.SHAPES,
                           lighting_plans=lighting_plans_for(quote)[1], lights_missing=lights_without_lumens() if quote.lighting_room or request.args.get("lighting") else [],
                           sheet_categories=[row[0] for row in db.session.query(PriceItem.category).filter(PriceItem.category != UNCONFIRMED).distinct().order_by(PriceItem.category)])


# ---------------- A price from the internet (1.60.0) ----------------
# The user (Dec 7, 2026): "for each quote item that it doesnt have on file ... can the ai just get a price from the internet of a part
# matching whats typed in? ... ill just be okay with that and we can save that item", "it should also show a little image of what it
# found and a link to where its from so you can click it". Only when a person presses Find a price online (one AI call with web
# search, at most WEB_PRICE_TIMEOUT s, no retries); the page the AI names is then opened by the site itself to see the price is
# really there (`seen`: True · False · None when the store would not show the page to a program). Nothing is priced or saved until
# the person presses Use this price, which goes through Type it in (the item, its link and its picture kept on the Pricing Sheet).
WEB_PRICE_TIMEOUT = 90
WEB_CHECK_TIMEOUT = 8
WEB_PICTURE_MAX = 3 * 1024 * 1024
WEB_TRANSPORT = None              # tests: a function(url) -> (status, bytes, content type)
WEB_PRICE_SCHEMA = {"type": "object", "additionalProperties": False,
                    "required": ["found", "product_name", "price", "unit", "store", "url", "image_url", "part_number", "note"],
                    "properties": {"found": {"type": "boolean"}, "product_name": {"type": "string"}, "price": {"type": "number", "minimum": 0},
                                   "unit": {"type": "string"}, "store": {"type": "string"}, "url": {"type": "string"},
                                   "image_url": {"type": "string"}, "part_number": {"type": "string"}, "note": {"type": "string"}}}


def quote_web_prices(quote):
    try:
        value = json.loads(quote.web_prices_json or "{}")
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def public_https(url):
    """A web address the site may open: https, a real host name (never an IP address, localhost or a local name)."""
    try:
        parts = urlsplit(str(url or "").strip())
    except ValueError:
        return False
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host or "." not in host or host.endswith((".local", ".internal", ".localhost")) or host == "localhost":
        return False
    try:
        ipaddress.ip_address(host)
        return False
    except ValueError:
        return True


def fetch_public(url, limit=2_000_000):
    """(status, bytes, content type) of a public https page or picture, or None. Never raises; a few seconds at most."""
    if not public_https(url):
        return None
    try:
        if WEB_TRANSPORT is not None:
            return WEB_TRANSPORT(url)
        with httpx.Client(timeout=WEB_CHECK_TIMEOUT, follow_redirects=True, max_redirects=4,
                          headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/151 Safari/537.36",
                                   "Accept-Language": "en-US,en;q=0.9"}) as client:
            with client.stream("GET", url) as response:
                if not public_https(str(response.url)):
                    return None
                body = b""
                for chunk in response.iter_bytes():
                    body += chunk
                    if len(body) > limit:
                        break
                return response.status_code, body[:limit], response.headers.get("content-type", "")
    except Exception:  # noqa: BLE001
        return None


def price_on_page(html, price):
    """Is this price written on the page (189.97, 189.97 with a comma, $189.97)?"""
    text = html.decode("utf-8", "replace") if isinstance(html, bytes) else str(html)
    return any(form in text for form in {f"{price:.2f}", f"{price:,.2f}"})


def page_picture(html, base):
    """The product picture a page names for sharing (og:image / twitter:image), as a full address, or ''."""
    text = html.decode("utf-8", "replace") if isinstance(html, bytes) else str(html)
    found = re.search(r'<meta[^>]+(?:property|name)=["\'](?:og:image|twitter:image)(?::src)?["\'][^>]*content=["\']([^"\']+)', text, re.IGNORECASE) \
        or re.search(r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:property|name)=["\'](?:og:image|twitter:image)', text, re.IGNORECASE)
    return urljoin(base, unescape(found.group(1))) if found else ""


def find_price_online(name, job=None):
    """One AI call with web search: a product page selling this part, its price per unit, store, picture and part number. Then the
    page is opened to see the price is really on it. Returns the find (found False with a note when nothing fits). Raises when the
    assistant isn't connected."""
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("Finding a price online needs the AI connection (Settings → AI).")
    instructions = ("You find the current price of one part for Power House Electrical Solutions, an electrical contractor in "
                    "central Pennsylvania. Search the web for a product page that sells exactly this part (or the closest standard "
                    "match: same kind, size, rating and material), preferring electrical suppliers and home centers (Cooper "
                    "Electric, Graybar, Platt, Grainger, Zoro, Home Depot, Lowe's, Amazon, the maker's store). Return ONE product page "
                    "you actually found in the search, its listed price for one unit as sold (unit: ea, ft, box, roll, pack...), the "
                    "store's name, the product picture's address when the page or search shows one, and the maker's part number. "
                    "Never invent a price, a page or a picture: when no page you found shows a price, set found to false and say why "
                    "in note. Keep note to one short sentence about how well it matches (size, brand, or a substitute).")
    asked = f"Part: {name}" + (f"\nJob (for context only): {job.title} — {(job.description or '')[:300]}" if job is not None else "")
    response = OpenAI(max_retries=0).responses.create(model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"), instructions=instructions, input=asked,
                                                      tools=[{"type": "web_search"}], timeout=WEB_PRICE_TIMEOUT,
                                                      text={"format": {"type": "json_schema", "name": "powerhouse_web_price", "schema": WEB_PRICE_SCHEMA, "strict": True}})
    try:
        find = json.loads(response.output_text or "{}")
    except ValueError:
        find = {}
    url = str(find.get("url") or "").strip()
    try:
        price = round(float(find.get("price") or 0), 2)
    except (TypeError, ValueError):
        price = 0.0
    if not find.get("found") or price <= 0 or not public_https(url):
        return {"found": False, "note": str(find.get("note") or "No store page with a price was found for it.")[:300], "at": time.time()}
    result = {"found": True, "name": " ".join(str(find.get("product_name") or name).split())[:180], "price": price,
              "unit": normalize_pricing_unit(find.get("unit")) or "ea", "store": str(find.get("store") or urlsplit(url).hostname)[:80],
              "url": url[:400], "image": "", "part": str(find.get("part_number") or "")[:100], "note": str(find.get("note") or "")[:300],
              "seen": None, "at": time.time()}
    image = str(find.get("image_url") or "").strip()
    page = fetch_public(url)
    if page and page[0] == 200 and "html" in (page[2] or "html"):
        result["seen"] = price_on_page(page[1], price)
        image = image if public_https(image) else page_picture(page[1], url)
    result["image"] = image[:600] if public_https(image) else ""
    return result


@app.route("/quotes/<int:quote_id>/web-price", methods=["POST"])
@login_required
def quote_web_price(quote_id):
    """Find a price online for one item that needs a price (the person pressed it). Kept on the quote; {find}."""
    check_csrf()
    if not current_user.can("view_quoting"):
        abort(403)
    quote = db.get_or_404(Quote, quote_id)
    key = request.form.get("key", "").strip()[:200]
    name = " ".join(request.form.get("name", "").split())[:180]
    if quote.status != "draft" or not key or not name:
        return jsonify({"error": "That item is no longer waiting for a price."}), 400
    job = quote.job
    db.session.commit()                                       # never hold the database while the AI searches
    try:
        find = find_price_online(name, job)
    except Exception as error:  # noqa: BLE001
        app.logger.warning("Finding a price online for %r failed: %s", name, error)
        words = str(error) if isinstance(error, RuntimeError) else "The search didn't answer in time. Try again, or search Cooper."
        return jsonify({"error": words[:300]}), 503
    quote = db.session.get(Quote, quote_id)
    kept = quote_web_prices(quote)
    kept[key] = find
    quote.web_prices_json = json.dumps(kept)
    db.session.commit()
    return jsonify(find)


@app.route("/quotes/<int:quote_id>/likely-matches", methods=["POST"])
@login_required
def quote_likely_matches(quote_id):
    """The open quote page asks for the likely matches it did not wait for (1.58.4): a few seconds' worth per ask, kept on
    the quote; {"left": how many still to look for}. The page reloads its Needs a price list when none are left."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    groups = build_missing_quote_groups(quote, seconds=MATCHES_ASK_SECONDS) if quote.options else []
    return jsonify({"left": sum(1 for group in groups if group.get("matches_pending"))})


@app.route("/quotes/<int:quote_id>/caden-stop", methods=["POST"])
@login_required
def caden_stop(quote_id):
    """Stop waiting: the page stops showing Caden at work (if he is still running he finishes in the background, and his
    options appear when he does); the message can be sent again."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.ai_working_since:
        retire_caden_run(quote)
        quote.messages.append(QuoteMessage(role="assistant", content="You stopped waiting for this build. Send your message again when you're ready; "
                                           "your conversation and draft are saved."))
        db.session.commit()
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#caden")


@app.route("/quotes/<int:quote_id>/caden-status")
@login_required
def caden_status(quote_id):
    """For the page while Caden works: still working, and for how long."""
    quote = db.get_or_404(Quote, quote_id)
    working = caden_busy(quote)
    seconds = int((datetime.utcnow() - quote.ai_working_since).total_seconds()) if working else 0
    return jsonify({"working": working, "seconds": seconds, "messages": len(quote.messages), "stage": quote.ai_stage if working else ""})


@app.route("/quotes/<int:quote_id>/option-count", methods=["POST"])
@login_required
def set_quote_option_count(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "draft":
        flash("Confirmed quotes keep their original option count.", "error")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    option_count = clean_option_count(request.form.get("option_count"), None)
    if option_count is None:
        flash(f"Type how many options you want, from {MIN_OPTIONS} to {MAX_OPTIONS}.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    if quote.option_count != option_count:
        if quote.ai_working_since:
            retire_caden_run(quote)              # the build in progress was for the old number: it will not write its options
        quote.option_count = option_count
        quote.options.clear()
        quote.ai_snapshot_json = ""
        quote.messages.append(QuoteMessage(role="user", content=f"Build exactly {option_count} options from now on. The previous draft was intentionally cleared when I changed the option count."))
        db.session.commit()
        flash(f"Switched to {option_count} options. Send Caden the scope or ask it to rebuild.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


@app.route("/quotes/<int:quote_id>/kind", methods=["POST"])
@login_required
def set_quote_kind(quote_id):
    """Residential (everything as it was) or Commercial (1 option by default, plain scope wording, no fluff)."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    kind = request.form.get("kind", "")
    if quote.status != "draft" or kind not in ("residential", "commercial"):
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    if quote.kind != kind:
        quote.kind = kind
        wanted = 1 if kind == "commercial" else (6 if quote.option_count == 1 else quote.option_count)
        if quote.option_count != wanted:
            if quote.ai_working_since:
                retire_caden_run(quote)
            quote.option_count = wanted
            quote.options.clear()
            quote.ai_snapshot_json = ""
        reprice_quote_labor(quote)
        quote.messages.append(QuoteMessage(role="user", content=f"This is a {kind} quote. Build exactly {quote.option_count} option"
                                           f"{'' if quote.option_count == 1 else 's'} from now on." + (" Plain scope wording, no fluff." if kind == "commercial" else "")))
        db.session.commit()
        flash(f"{kind.title()} quote: {quote.option_count} option{'' if quote.option_count == 1 else 's'}" +
              (", plain scope wording." if kind == "commercial" else "."), "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


def quote_needs_setup(quote):
    """1.85.0 (the user, Dec 11, 2026: "make the number of options selector and the residential commercial selector to popup on screen and make
    you confirm what it is before any quoting can be done. you cant click off the popup you have to confirm"): a draft with nothing built yet
    whose kind and number of options nobody has confirmed. Nothing quotes until they are (`confirm_quote_setup`)."""
    return quote.status == "draft" and quote.setup_confirmed_at is None and not quote.options


SETUP_FIRST = "Confirm Residential or Commercial and how many options first."
app.jinja_env.globals["quote_needs_setup"] = quote_needs_setup


@app.route("/quotes/<int:quote_id>/setup", methods=["POST"])
@login_required
def confirm_quote_setup(quote_id):
    """The popup's Confirm: the quote's kind and number of options, as picked, then quoting can start."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "draft":
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    kind = request.form.get("kind", "")
    option_count = clean_option_count(request.form.get("option_count"), None)
    if kind not in ("residential", "commercial") or option_count is None:
        flash(f"Pick Residential or Commercial and type how many options, from {MIN_OPTIONS} to {MAX_OPTIONS}.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    changed = quote.kind != kind or quote.option_count != option_count
    if changed:
        if quote.ai_working_since:
            retire_caden_run(quote)
        quote.kind, quote.option_count = kind, option_count
        quote.options.clear()
        quote.ai_snapshot_json = ""
        reprice_quote_labor(quote)
    quote.setup_confirmed_at = datetime.utcnow()
    if changed or quote.messages:
        quote.messages.append(QuoteMessage(role="user", content=f"This is a {kind} quote. Build exactly {option_count} option"
                                           f"{'' if option_count == 1 else 's'}." + (" Plain scope wording, no fluff." if kind == "commercial" else "")))
    if quote.job.kind not in JOB_KINDS:                    # 1.90.0: a job not marked yet takes what the quote is
        quote.job.kind = kind
    db.session.commit()
    flash(f"{kind.title()} quote with {option_count} option{'' if option_count == 1 else 's'}. Go ahead and quote.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


@app.route("/quotes/<int:quote_id>/manual-outcome", methods=["POST"])
@login_required
def upload_manual_quote_outcome(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    upload = request.files.get("manual_quote")
    if not upload or not upload.filename:
        flash("Choose the manual quote file you actually used.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    extension = os.path.splitext(upload.filename)[1].lower()
    if extension not in {".pdf", ".txt", ".md", ".csv", ".png", ".jpg", ".jpeg", ".webp"}:
        flash("Manual quotes must be PDF, TXT, MD, CSV, PNG, JPG, or WEBP.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    caden = AiAgent.query.filter(db.func.lower(AiAgent.name) == "caden").first()
    if caden is None:
        flash("Caden is not configured in Settings.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    upload_dir = os.path.join(basedir, "static", "uploads", "agents", str(caden.id))
    os.makedirs(upload_dir, exist_ok=True)
    stored_name = f"{secrets.token_hex(10)}-{secure_filename(upload.filename)}"
    path = os.path.join(upload_dir, stored_name); upload.save(path)
    extracted = ""
    if extension in {".pdf", ".txt", ".md", ".csv"}:
        try: extracted = extract_reference_text(path, extension)
        except Exception: app.logger.exception("Manual quote text extraction failed")
    notes = request.form.get("manual_quote_notes", "").strip()
    final_snapshot = serialize_quote_snapshot(quote)
    outcome = ManualQuoteUpload(quote=quote, uploaded_by=current_user, original_name=upload.filename, stored_name=stored_name, extracted_text=extracted, notes=notes, ai_snapshot_json=quote.ai_snapshot_json or "", final_snapshot_json=final_snapshot)
    db.session.add(outcome)
    reference_title = f"Manual quote outcome — Job #{quote.job.job_number} — {upload.filename}"
    db.session.add(AgentReferenceFile(agent=caden, original_name=reference_title, stored_name=stored_name, extracted_text=extracted))
    knowledge_content = f"The first Caden draft was not the final quote used for Job #{quote.job.job_number}. Administrator notes: {notes or 'No notes supplied.'}\n\nUse this outcome as correction evidence. Preserve documented manual decisions and identify recurring differences instead of repeating them."
    if extracted: knowledge_content += "\n\nMANUAL QUOTE TEXT:\n" + extracted[:20000]
    db.session.add(AgentKnowledge(agent=caden, title=f"Manual outcome — Job #{quote.job.job_number} — {datetime.utcnow().strftime('%Y-%m-%d %H:%M')}", category="Quote outcomes", content=knowledge_content, active=True))
    db.session.commit()
    flash("Manual outcome saved. It is now visible in Caden's knowledge and retained with this quote for AI-vs-final comparison.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


@app.route("/quotes/manual-outcomes/<int:outcome_id>/file")
@login_required
def manual_quote_file(outcome_id):
    outcome = db.get_or_404(ManualQuoteUpload, outcome_id)
    caden = AiAgent.query.filter(db.func.lower(AiAgent.name) == "caden").first_or_404()
    return send_from_directory(os.path.join(basedir, "static", "uploads", "agents", str(caden.id)), outcome.stored_name, as_attachment=request.args.get("download") == "1")


MATCHES_KEEP_HOURS = 12         # likely matches kept on a quote are looked for again after this
MATCHES_PAGE_SECONDS = 1        # a quote page spends at most this long looking for likely matches; the page asks for the rest
MATCHES_ASK_SECONDS = 8         # each time the open page asks for more (quote_likely_matches)


def kept_sheet_matches(quote):
    """{group key: {"ids": [...], "at": unix time}} kept on the quote, the stale ones left out."""
    try:
        kept = json.loads(quote.sheet_matches_json or "{}")
    except ValueError:
        return {}
    if not isinstance(kept, dict):
        return {}
    fresh = time.time() - MATCHES_KEEP_HOURS * 3600
    return {key: row for key, row in kept.items() if isinstance(row, dict) and isinstance(row.get("ids"), list) and (row.get("at") or 0) > fresh}


def find_group_matches(quote, groups, seconds):
    """Look for likely Pricing Sheet matches for the groups not found yet, for at most `seconds` (one search at least), and keep
    what was found on the quote (one quick UPDATE, never holding the database while searching). Fills each group's
    suggested_items; a group not searched yet keeps matches_pending. Returns how many are still pending."""
    kept = kept_sheet_matches(quote)
    wanted = {i for key, row in kept.items() for i in row["ids"]}
    items = {item.id: item for item in PriceItem.query.filter(PriceItem.id.in_(wanted), PriceItem.active.is_(True)).all()} if wanted else {}
    started, found = time.monotonic(), {}
    for group in groups:
        row = kept.get(group["key"])
        if row is not None:
            group["suggested_items"], group["matches_pending"] = [items[i] for i in row["ids"] if i in items], False
        elif seconds is not None and found and time.monotonic() - started >= seconds:
            group["suggested_items"], group["matches_pending"] = [], True          # out of time: the page asks for it
        else:
            group["suggested_items"], group["matches_pending"] = [item for score, item in sheet_matches(group["name"], limit=5)], False
            found[group["key"]] = {"ids": [item.id for item in group["suggested_items"]], "at": time.time()}
    if found and seconds is not None:                                           # only the page and its asks keep them (others may hold unsaved work)
        keys = {group["key"] for group in groups}
        kept = {key: row for key, row in kept.items() if key in keys}           # priced items drop off
        kept.update(found)
        db.session.commit()                                                     # nothing held while it searched
        try:
            db.session.execute(db.text("UPDATE quote SET sheet_matches_json = :v WHERE id = :i"), {"v": json.dumps(kept), "i": quote.id})
            db.session.commit()
            db.session.expire(quote, ["sheet_matches_json"])
        except Exception:  # noqa: BLE001
            db.session.rollback()
            app.logger.warning("Keeping likely matches on quote %s failed", quote.id)
    return sum(1 for group in groups if group.get("matches_pending"))


def similar(a, b, cut):
    """SequenceMatcher(a, b).ratio() when it can reach `cut`, else 0.0: the cheap upper bounds are checked first (same answer)."""
    matcher = SequenceMatcher(None, a, b)
    if matcher.real_quick_ratio() < cut or matcher.quick_ratio() < cut:
        return 0.0
    return matcher.ratio()


def build_missing_quote_groups(quote, seconds=None):
    """The unpriced lines on a draft, grouped by name, each with likely Services and Pricing Sheet items. The Pricing Sheet
    can hold Cooper's whole catalog, so items come from sheet_matches (a narrowed search), never a scan of every item;
    the page searches the rest as you type. 1.58.4: matches found are kept on the quote, and with `seconds` the search
    stops after that long (the groups left get matches_pending; the page asks for them: quote_likely_matches)."""
    grouped = {}
    services = services_for(quote).order_by(Service.name).all()
    names = {item.id: normalize_item_name(item.name) for item in services}
    for option in quote.options:
        for line in option.lines:
            if not line.is_missing:
                continue
            key = normalize_item_name(line.service_name) or f"line-{line.id}"
            matching_key = key if key in grouped else next((existing_key for existing_key in grouped if not existing_key.startswith("line-") and similar(existing_key, key, .88) >= .88), key)
            group = grouped.setdefault(matching_key, {"key": matching_key, "name": line.service_name, "lines": [], "tiers": []})
            group["lines"].append(line)
            if option.tier not in group["tiers"]:
                group["tiers"].append(option.tier)
    for group in grouped.values():
        target = normalize_item_name(group["name"])
        service_scores = [(similar(target, names[item.id], .22), item) for item in services]
        group["suggested_services"] = [item for score, item in sorted(service_scores, key=lambda pair: (-pair[0], pair[1].name))[:5] if score >= .22]
        suggested_service_ids = {item.id for item in group["suggested_services"]}
        group["other_services"] = [item for item in services if item.id not in suggested_service_ids]
    groups = list(grouped.values())
    find_group_matches(quote, groups, seconds)
    return groups


def build_ai_pricing_repair(quote, repair_instructions, only_missing_key=""):
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("Connect the OpenAI API before using Caden's pricing repair.")
    missing_groups = build_missing_quote_groups(quote)
    if only_missing_key:
        missing_groups = [group for group in missing_groups if group["key"] == only_missing_key]
    if not missing_groups:
        raise ValueError("That missing pricing issue is no longer available.")
    services = [{"service_id": row.id, "name": row.name, "example_quantity": row.example_quantity, "material_price": round(row.material_total, 2), "labor_hours": round(row.labor_hours, 4), "installed_price": round(row.example_total, 2)} for row in services_for(quote).order_by(Service.name).all()]
    def _repair_row(row):
        return {"price_item_id": row.id, "name": row.name, "unit": row.unit, "material_unit_price": round(row.price, 2), "labor_hours_per_unit": round(row.labor_hours_per_unit, 4)}
    items = [_repair_row(row) for row in relevant_price_items([repair_instructions] + [group["name"] for group in missing_groups], limit=400)]
    if caden_uses_unconfirmed():
        items += [dict(_repair_row(row), unconfirmed=True) for row in relevant_unconfirmed([repair_instructions] + [group["name"] for group in missing_groups], limit=40)]
    agent = AiAgent.query.filter(db.func.lower(AiAgent.name) == "caden", AiAgent.active.is_(True)).first()
    instructions = f"""You are Caden's structured pricing-repair tool.
{build_agent_context(agent)}

Translate the administrator's plain-language installation details into exact existing Service and Pricing Sheet IDs. Respect quantities and units exactly. A Service is a complete packaged scope; a Pricing Sheet item is a per-unit component with its own material price and saved labor hours per unit. If the administrator states labor time for an item, return a labor update for that exact item. If a selected item has zero labor hours and the editable agent knowledge explicitly supplies a labor estimate, save that estimate too. Otherwise leave labor at zero and explain what is still needed. Never invent an ID, price, quantity, or labor time. If an exact catalog match is unavailable, leave that repair unresolved and explain what Pricing Sheet item or Service must be created.

MISSING_GROUPS:
{json.dumps([{"missing_key": group["key"], "name": group["name"], "tiers": group["tiers"]} for group in missing_groups])}

SERVICE_LIBRARY:
{json.dumps(services)}

PRICE_LIBRARY:
{json.dumps(items)}
"""
    schema = {
        "type": "object",
        "properties": {
            "message": {"type": "string"},
            "labor_updates": {"type": "array", "items": {"type": "object", "properties": {"price_item_id": {"type": "integer"}, "hours_per_unit": {"type": "number", "minimum": 0}}, "required": ["price_item_id", "hours_per_unit"], "additionalProperties": False}},
            "repairs": {"type": "array", "items": {"type": "object", "properties": {
                "missing_key": {"type": "string"},
                "services": {"type": "array", "items": {"type": "object", "properties": {"service_id": {"type": "integer"}, "multiplier": {"type": "number", "exclusiveMinimum": 0}}, "required": ["service_id", "multiplier"], "additionalProperties": False}},
                "items": {"type": "array", "items": {"type": "object", "properties": {"price_item_id": {"type": "integer"}, "quantity": {"type": "number", "exclusiveMinimum": 0}}, "required": ["price_item_id", "quantity"], "additionalProperties": False}},
                "unresolved_reason": {"type": "string"},
            }, "required": ["missing_key", "services", "items", "unresolved_reason"], "additionalProperties": False}},
        },
        "required": ["message", "labor_updates", "repairs"],
        "additionalProperties": False,
    }
    response = OpenAI().responses.create(model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"), instructions=instructions, input=repair_instructions, text={"format": {"type": "json_schema", "name": "powerhouse_pricing_repair", "schema": schema, "strict": True}})
    return json.loads(response.output_text)


def apply_ai_pricing_repair(quote, result):
    active_items = {row.id: row for row in PriceItem.query.filter_by(active=True).all()}
    services = {row.id: row for row in services_for(quote).all()}
    rate = get_labor_rate()
    labor_updates = 0
    for update in result.get("labor_updates", []):
        item = active_items.get(update.get("price_item_id"))
        hours = float(update.get("hours_per_unit", -1))
        if item is None or hours < 0:
            continue
        item.labor_hours_per_unit = hours
        labor_updates += 1
        for option in quote.options:
            for line in option.lines:
                if line.price_item_id == item.id:
                    line.labor_hours_per_unit = hours
                    line.labor_rate_snapshot = rate
                    line.material_unit_price = item.price
                    line.unit_price = item.price + (hours * rate)

    groups = {group["key"]: group for group in build_missing_quote_groups(quote)}
    repaired_groups = 0
    unresolved = []
    for repair in result.get("repairs", []):
        group = groups.get(repair.get("missing_key"))
        selected_services = [(services.get(row.get("service_id")), float(row.get("multiplier", 0))) for row in repair.get("services", [])]
        selected_items = [(active_items.get(row.get("price_item_id")), float(row.get("quantity", 0))) for row in repair.get("items", [])]
        selected_services = [(row, quantity) for row, quantity in selected_services if row is not None and quantity > 0]
        selected_items = [(row, quantity) for row, quantity in selected_items if row is not None and quantity > 0]
        if group is None or not (selected_services or selected_items):
            if repair.get("unresolved_reason"):
                unresolved.append(repair["unresolved_reason"].strip())
            continue
        lines_by_option = {}
        for line in group["lines"]:
            lines_by_option.setdefault(line.option, []).append(line)
        for option, old_lines in lines_by_option.items():
            first_position = min(line.position for line in old_lines)
            for line in old_lines:
                option.lines.remove(line)
            position = first_position
            for service, quantity in selected_services:
                existing = next((line for line in option.lines if line.service_id == service.id), None)
                if existing:
                    existing.multiplier += quantity
                else:
                    option.lines.append(QuoteOptionService(service=service, service_name=service.name, example_quantity=service.example_quantity, multiplier=quantity, unit_price=service.example_total, material_unit_price=service.material_total, labor_hours_per_unit=service.labor_hours, labor_rate_snapshot=rate, position=position))
                    position += 1
            for item, quantity in selected_items:
                existing = next((line for line in option.lines if line.price_item_id == item.id), None)
                if existing:
                    existing.multiplier += quantity
                else:
                    option.lines.append(QuoteOptionService(price_item=item, service_name=item.name, example_quantity=f"1 {item.unit}", multiplier=quantity, unit_price=item.price + (item.labor_hours_per_unit * rate), material_unit_price=item.price, labor_hours_per_unit=item.labor_hours_per_unit, labor_rate_snapshot=rate, position=position))
                    position += 1
        repaired_groups += 1
    return repaired_groups, labor_updates, unresolved


@app.route("/quotes/<int:quote_id>/ai-repair-pricing", methods=["POST"])
@login_required
def ai_repair_quote_pricing(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "draft":
        flash("Only a draft quote can be repaired.", "error")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    repair_instructions = request.form.get("repair_instructions", "").strip()
    missing_key = request.form.get("missing_key", "").strip()
    if not repair_instructions:
        flash("Tell Caden what parts, quantities, or labor time should be used.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    quote.messages.append(QuoteMessage(role="user", content=f"Pricing repair details: {repair_instructions}"))
    db.session.commit()
    try:
        result = build_ai_pricing_repair(quote, repair_instructions, missing_key)
        repaired, learned, unresolved = apply_ai_pricing_repair(quote, result)
        response_message = result.get("message", "Pricing details reviewed.").strip()
        if unresolved:
            response_message += " Still needed: " + " ".join(unresolved)
        quote.messages.append(QuoteMessage(role="assistant", content=response_message))
        db.session.commit()
        flash(f"Caden repaired {repaired} pricing issue(s) and saved {learned} labor estimate(s).", "success")
    except Exception:
        app.logger.exception("AI pricing repair failed")
        db.session.rollback()
        flash("Caden could not apply that pricing repair. Your existing quote was not changed.", "error")
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


@app.route("/quotes/options/<int:option_id>/remove", methods=["POST"])
@login_required
def remove_draft_option(option_id):
    """The draft quote's Remove this option (asked first in the browser)."""
    check_csrf()
    option = db.get_or_404(QuoteOption, option_id)
    quote = option.quote
    back = url_for("quote_assistant", job_id=quote.job_id)
    if quote.status != "draft":
        flash("Remove an option from a sent quote in its manual editor.", "error")
        return redirect(back)
    name = option.tier
    why = remove_quote_option(option)
    if why:
        db.session.rollback()
        flash(f"{name} was not removed: {why}.", "error")
        return redirect(back + f"#option-{option.id}")
    quote.messages.append(QuoteMessage(role="assistant", content=f"{name} was removed from this quote; it now has {len(quote.options)} option{'' if len(quote.options) == 1 else 's'}."))
    db.session.commit()
    flash(f"Removed {name}.", "success")
    return redirect(back)


@app.route("/quote-options/<int:option_id>/edit", methods=["POST"])
@login_required
def edit_quote_option(option_id):
    check_csrf()
    option = db.get_or_404(QuoteOption, option_id)
    quote = option.quote
    if quote.status != "draft":
        return autosave_reply("Only draft options can be edited.", url_for("quote_presentation", quote_id=quote.id))
    title = request.form.get("title", "").strip()
    if not title:
        return autosave_reply("The option title is required.", url_for("quote_assistant", job_id=quote.job_id))
    option.title = title
    option.description = request.form.get("description", "").strip()
    option.bullets_json = json.dumps([line.strip(" •-\t") for line in request.form.get("bullets", "").splitlines() if line.strip(" •-\t")])
    option.manually_edited = True
    line_ids = request.form.getlist("line_id[]")
    names = request.form.getlist("line_name[]")
    quantities = request.form.getlist("line_quantity[]")
    materials = request.form.getlist("line_material[]")
    labor_hours = request.form.getlist("line_labor_hours[]")
    sources = request.form.getlist("line_source[]")
    markups = request.form.getlist("line_markup[]")
    delete_line_ids = set(request.form.getlist("delete_line_ids"))
    option_lines = {str(line.id): line for line in option.lines}
    commercial = quote.kind == "commercial"
    try:
        for index, line_id in enumerate(line_ids):
            line = option_lines.get(line_id)
            if line is None:
                continue
            if line_id in delete_line_ids:
                option.lines.remove(line)
                continue
            quantity = float(quantities[index]); material = float(materials[index]); hours = float(labor_hours[index])
            if quantity <= 0 or material < 0 or hours < 0:
                raise ValueError
            hours_changed = abs((line.labor_hours_per_unit or 0) - hours) > 1e-9
            line.service_name = names[index].strip() or line.service_name
            line.multiplier = quantity
            line.material_unit_price = material
            line.labor_hours_per_unit = hours
            line.labor_rate_snapshot = quote.labor_rate
            line.unit_price = material + (hours * line.labor_rate_snapshot)
            if index < len(markups):
                line.markup_pct = clean_markup(markups[index])
            line.manually_edited = True
            if index < len(sources):
                set_line_source(line, sources[index], material)
            if commercial and line.is_missing and (material > 0 or hours > 0):
                line.manual_priced = True          # commercial lines are mostly priced by hand: a typed price prices it
            # a residential line with no Pricing Sheet item or Service stays "needs a price": typed figures never price it
            if line.service_id and hours_changed:
                line.labor_typed_hours = hours        # 1.86.0 (the user: "even though it says it saves it doesnt save"): a part change no longer puts it back
            if line.price_item and hours > 0 and (hours_changed or not line.price_item.labor_hours_per_unit):
                line.price_item.labor_hours_per_unit = hours          # typed labor is kept on the Pricing Sheet item: never typed again
        new_name = request.form.get("new_line_name", "").strip()
        if new_name:
            new_quantity = float(request.form.get("new_line_quantity", "1")); new_material = float(request.form.get("new_line_material", "0")); new_labor = float(request.form.get("new_line_labor_hours", "0"))
            if new_quantity <= 0 or new_material < 0 or new_labor < 0:
                raise ValueError
            rate = get_labor_rate()
            line = QuoteOptionService(service_name=new_name, example_quantity="Pricing pending", multiplier=new_quantity, unit_price=0, manually_edited=True, position=len(option.lines),
                                      markup_pct=clean_markup(request.form.get("new_line_markup", "")))
            option.lines.append(line)               # listed under Needs a price, to be matched to the Pricing Sheet
            picked = request.form.get("new_line_item", "")
            picked = db.session.get(PriceItem, int(picked)) if picked.isdigit() else None
            if picked is not None and picked.active:
                # 1.77.0 (the user, Dec 11, 2026: "when adding line items i want to be able to see existing pricing sheet materials below
                # to select. but if its not in the pricing sheet thats fine to"): a picked Pricing Sheet item prices the line from the sheet
                price_line_from_item(line, picked)
                if new_labor > 0 and new_labor != (picked.labor_hours_per_unit or 0):
                    line.labor_hours_per_unit = new_labor; line.unit_price = line.material_unit_price + new_labor * line.labor_rate_snapshot
                    if not picked.labor_hours_per_unit:
                        picked.labor_hours_per_unit = new_labor        # a labor time typed for an item without one is kept on the sheet
                if commercial:
                    line.labor_rate_snapshot = quote.labor_rate; line.unit_price = line.material_unit_price + line.labor_hours_per_unit * line.labor_rate_snapshot
            elif commercial and (new_material > 0 or new_labor > 0):
                line.material_unit_price = new_material; line.labor_hours_per_unit = new_labor; line.labor_rate_snapshot = quote.labor_rate
                line.unit_price = new_material + new_labor * line.labor_rate_snapshot; line.manual_priced = True; line.example_quantity = "1"
                set_line_source(line, request.form.get("new_line_source", ""), new_material)
            else:
                match = sheet_matches(new_name, limit=2)
                if match and match[0][0] >= SHEET_AUTO_SCORE and not (len(match) > 1 and match[1][0] >= SHEET_AUTO_SCORE):
                    price_line_from_item(line, match[0][1])
    except (ValueError, IndexError):
        db.session.rollback()
        return autosave_reply("Quantities must be greater than zero; material prices, labor hours and mark-ups cannot be negative (a mark-up is at most %g%%)." % MARKUP_MAX,
                              url_for("quote_assistant", job_id=quote.job_id))
    said = f'Manual option edit: {option.tier} is now titled "{option.title}" with updated wording, quantities, material pricing, and labor. Preserve these decisions if the quote is reworked.'
    last = max(quote.messages, key=lambda m: m.id or 0, default=None)
    if last is None or last.content != said:        # 1.79.0: saving by itself after every change notes the edit once, not every time
        quote.messages.append(QuoteMessage(role="user", content=said))
    db.session.commit()
    return autosave_reply(None, url_for("quote_assistant", job_id=quote.job_id) + f"#option-{option.id}", f"Saved the {option.tier} option.")


def autosave_reply(error, back, done=None):
    """1.79.0 (the user, Dec 11, 2026: "you should have to click save this option when you keep doing manual changes on generate quote. just
    always save after something is done"): the quote page saves by itself (X-Autosave) and gets a small answer; a plain post still flashes and
    comes back as before."""
    if request.headers.get("X-Autosave"):
        return jsonify({"ok": error is None, "error": error, "message": done or ""}), (200 if error is None else 400)
    if error:
        flash(error, "error")
    elif done:
        flash(done, "success")
    return redirect(back)


MARKUP_MAX = 1000          # 1.61.0: a line's mark-up %, on the part cost only
app.jinja_env.globals["MARKUP_MAX"] = MARKUP_MAX


def clean_markup(value):
    """A typed mark-up %: blank is 0; negative, over MARKUP_MAX or not a number is refused (ValueError)."""
    text = str(value or "").strip().rstrip("%").strip()
    if not text:
        return 0.0
    pct = float(text)
    if pct != pct or pct < 0 or pct > MARKUP_MAX:
        raise ValueError
    return round(pct, 4)


@app.route("/quotes/<int:quote_id>/repair-missing", methods=["POST"])
@login_required
def repair_quote_missing(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "draft":
        flash("Only a draft quote can be repaired.", "error")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    missing_key = request.form.get("missing_key", "").strip()
    lines = []
    for option in quote.options:
        for line in option.lines:
            if not line.is_missing:
                continue
            line_key = normalize_item_name(line.service_name) or f"line-{line.id}"
            if line_key == missing_key or (not line_key.startswith("line-") and not missing_key.startswith("line-") and SequenceMatcher(None, line_key, missing_key).ratio() >= .88):
                lines.append(line)
    if not lines:
        flash("That missing line has already been fixed or is no longer available.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    strategy = request.form.get("strategy", "")
    try:
        quantity = float(request.form.get("quantity", "1"))
    except ValueError:
        quantity = 0
    if quantity <= 0:
        flash("Quantity or multiplier must be greater than zero.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id, repair=missing_key))

    original_name = lines[0].service_name
    mapping_message = ""
    if strategy == "service":
        service = db.session.get(Service, request.form.get("service_id", type=int))
        if service is None or not service_fits(service, quote):
            flash("Select an existing service." if service is None else
                  f"{service.name} is a {service.markets} Service: this is a {market_of(quote)} quote.", "error")
            return redirect(url_for("quote_assistant", job_id=quote.job_id, repair=missing_key))
        for line in lines:
            line.service = service; line.price_item = None; line.service_name = service.name
            line.example_quantity = service.example_quantity; line.multiplier = quantity; line.unit_price = service.example_total
            line.material_unit_price = service.material_total; line.labor_hours_per_unit = service.labor_hours; line.labor_rate_snapshot = get_labor_rate()
        mapping_message = f'Pricing repair: "{original_name}" was mapped to service #{service.id} "{service.name}" at a {quantity:g}× multiplier. Respect this explicit mapping if the quote is reworked.'
        flash(f'Linked "{original_name}" to {quantity:g} × {service.name}.', "success")
    elif strategy == "new_item":
        flash("Add new items on the Pricing Sheet itself, then match them here. A quote never creates Pricing Sheet items.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id, repair=missing_key))
    elif strategy in {"price_item", "new_item"}:
        if strategy == "price_item":
            price_item = db.session.get(PriceItem, request.form.get("price_item_id", type=int))
            if price_item is None:
                flash("Select a Pricing Sheet item.", "error")
                return redirect(url_for("quote_assistant", job_id=quote.job_id, repair=missing_key))
        else:
            item_name = request.form.get("new_item_name", "").strip() or original_name
            unit = request.form.get("new_item_unit", "ea").strip().casefold()
            if unit not in {"ea", "ft", "box", "roll", "lb", "job"}:
                unit = "ea"
            try:
                price = float(request.form.get("new_item_price", ""))
                labor_hours = float(request.form.get("new_item_labor_hours", "0") or 0)
            except ValueError:
                price = -1; labor_hours = -1
            if not item_name or price < 0 or labor_hours < 0:
                flash("Enter an item name, unit price, and non-negative labor time.", "error")
                return redirect(url_for("quote_assistant", job_id=quote.job_id, repair=missing_key))
            lookup_key = normalize_item_name(item_name)
            part_number = request.form.get("new_item_part_number", "").strip()
            price_item = find_duplicate_price_item(item_name, part_number, include_inactive=True)
            if price_item is None:
                price_item = PriceItem(name=item_name, lookup_key=lookup_key, category="Quote repair", unit=unit, price=price, labor_hours_per_unit=labor_hours, cooper_part_number=part_number, notes=f"Created while repairing quote for job #{quote.job.job_number}")
                db.session.add(price_item); db.session.flush()
            else:
                price_item.active = True; price_item.price = price; price_item.unit = unit; price_item.labor_hours_per_unit = labor_hours
        for line in lines:
            line.service = None; line.price_item = price_item; line.service_name = price_item.name
            line.example_quantity = f"1 {price_item.unit}"; line.multiplier = quantity
            line.material_unit_price = price_item.price; line.labor_hours_per_unit = price_item.labor_hours_per_unit; line.labor_rate_snapshot = get_labor_rate()
            line.unit_price = price_item.price + (price_item.labor_hours_per_unit * line.labor_rate_snapshot)
        mapping_message = f'Pricing repair: "{original_name}" was mapped to Pricing Sheet item #{price_item.id} "{price_item.name}" at quantity {quantity:g}. Respect this explicit mapping if the quote is reworked.'
        flash(f'Priced "{original_name}" as {quantity:g} × {price_item.name}.', "success")
    else:
        flash("Choose how to repair this missing line.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id, repair=missing_key))
    quote.messages.append(QuoteMessage(role="assistant", content=mapping_message))
    db.session.commit()
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


@app.route("/quotes/<int:quote_id>/start-over", methods=["POST"])
@login_required
def start_quote_over(quote_id):
    """Start over: this draft is deleted with everything in it (the conversation with Caden, every option and line, what
    needed a price, the lighting room) and a fresh, empty draft takes its place. Only a draft; confirmed versions stay."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    job_id = quote.job_id
    if quote.status != "draft":
        flash("Only a draft can be started over; confirmed versions are kept.", "error")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    if request.form.get("start_over") != "yes":
        flash("Start over was not confirmed, so nothing changed.", "error")
        return redirect(url_for("quote_assistant", job_id=job_id))
    for upload in list(quote.manual_outcomes):          # its files on disk are kept; only the draft's records go
        db.session.delete(upload)
    db.session.delete(quote)                           # messages, options and lines go with it
    db.session.commit()
    flash("Started over: the draft and everything Caden had on it are gone. This is a fresh start.", "success")
    return redirect(url_for("quote_assistant", job_id=job_id))


@app.route("/quotes/<int:quote_id>/use-sheet-item", methods=["POST"])
@login_required
def use_sheet_item(quote_id):
    """"Use this" in the Needs a price panel: price that one item from the chosen Pricing Sheet item (nothing else changes)."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "draft":
        flash("Only a draft quote can be priced here.", "error")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    index, _, item_id = request.form.get("pick", "").partition(":")
    key = request.form.get(f"key_{index}", "").strip()
    if item_id.startswith("s") and item_id[1:].isdigit():
        return use_service_for_missing(quote, key, db.session.get(Service, int(item_id[1:])))
    item = db.session.get(PriceItem, int(item_id)) if item_id.isdigit() else None
    if not key or item is None or not item.active:
        flash("That Pricing Sheet item is no longer available.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#needs-price")
    lines = [line for option in quote.options for line in option.lines if line.is_missing and
             ((normalize_item_name(line.service_name) or f"line-{line.id}") == key or
              (not key.startswith("line-") and SequenceMatcher(None, normalize_item_name(line.service_name), key).ratio() >= .88))]
    asked = lines[0].service_name if lines else key
    for line in lines:
        price_line_from_item(line, item)
    if lines:
        db.session.flush()
        for said in put_options_in_price_order(quote):
            quote.messages.append(QuoteMessage(role="assistant", content=said))
        confirmed = confirm_sheet_item(item, "when used on a quote")      # picking it is saying it's the right item
        quote.messages.append(QuoteMessage(role="assistant", content=f"Priced from the Pricing Sheet: {asked} → {item.name} at ${item.price:,.2f}/{item.unit}"
                                           + (f" + {item.labor_hours_per_unit:g} hr" if item.labor_hours_per_unit else "")
                                           + (f" It was Unconfirmed, so it's now a normal Pricing Sheet item in {item.category}." if confirmed else ".")))
        flash(f"{asked} is priced from the Pricing Sheet ({item.name})" + (f"; {item.name} is confirmed, in {item.category}." if confirmed else "."), "success")
    db.session.commit()
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + ("#needs-price" if quote.has_missing_pricing else ""))


def use_service_for_missing(quote, key, service):
    """Match an item that needs a price to a whole Service (its price is built from Pricing Sheet items)."""
    lines = [line for option in quote.options for line in option.lines if line.is_missing and
             ((normalize_item_name(line.service_name) or f"line-{line.id}") == key or
              (not key.startswith("line-") and SequenceMatcher(None, normalize_item_name(line.service_name), key).ratio() >= .88))]
    if not key or service is None or not lines:
        flash("That service or item is no longer available.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#needs-price")
    if not service_fits(service, quote):
        flash(f"{service.name} is a {service.markets} Service: this is a {market_of(quote)} quote.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#needs-price")
    asked = lines[0].service_name
    rate = get_labor_rate()
    for line in lines:
        line.service = service; line.price_item = None; line.manual_priced = False; line.service_name = service.name
        line.example_quantity = service.example_quantity; line.unit_price = service.example_total
        line.material_unit_price = service.material_total; line.labor_hours_per_unit = service.labor_hours; line.labor_rate_snapshot = rate
    quote.messages.append(QuoteMessage(role="assistant", content=f"Priced from the Services library: {asked} → {service.name}."))
    db.session.flush()
    apply_client_wording(quote)                           # 1.88.0
    db.session.commit()
    flash(f"{asked} is priced from the service {service.name}.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + ("#needs-price" if quote.has_missing_pricing else ""))


SEARCH_CANDIDATES = 1500


def search_terms(text):
    """What was typed, as search words (1.59.0): "16x16x8" (or "16 x 16 x 8", "16 by 16 by 8") is ONE size, other words are
    kept as typed. Returns [(kind, value)]: ("size", [16, 16, 8]) or ("word", "enclosures")."""
    text = " ".join(str(text or "").split())[:120]
    text = re.sub(r"(\d)\s*(?:x|×|by)\s*(?=\d)", r"\1x", text, flags=re.IGNORECASE)          # "16 x 16" -> "16x16"
    terms = []
    for word in text.split(" ")[:8]:
        word = word.strip(",;()")
        if not word:
            continue
        size = re.fullmatch(r"(\d+(?:\.\d+)?)(?:x(\d+(?:\.\d+)?))(?:x(\d+(?:\.\d+)?))?", word, re.IGNORECASE)
        terms.append(("size", [n for n in size.groups() if n]) if size else ("word", word))
    return terms


def word_stem(word):
    """A plural's stem, so "enclosures" finds "enclosure" and "boxes" finds "box"; short words are kept as typed."""
    low = word.lower()
    if len(low) > 4 and low.endswith(("ches", "shes", "xes", "sses")):
        return word[:-2]
    if len(low) > 3 and low.endswith("s") and not low.endswith("ss"):
        return word[:-1]
    return word


def size_pattern(numbers):
    """A size as a regular expression that reads Cooper's ways of writing it: 16x16x8, 16 x 16 x 8, 16in. x 16in. x 8in.,
    16" x 16" x 8", 16.00 X 16.00 X 8.00 (never 160x16 or 16x160)."""
    def number(n):
        whole, _, part = n.partition(".")
        part = part.rstrip("0")
        return r"(?<![\d.])" + re.escape(whole) + (r"\." + re.escape(part) + "0*" if part else r"(?:\.0+)?") + r"(?![\d])"
    gap = r"\s*(?:in\.?|inch(?:es)?|\"|''|”|-?in)?\s*(?:x|×|by)\s*"
    return re.compile(gap.join(number(n) for n in numbers), re.IGNORECASE)


def sheet_search_filter(term, columns):
    """One typed term as an SQL condition over the given text columns (any of them may hold it)."""
    kind, value = term
    if kind == "size":
        like = "%" + "%x%".join(value) + "%"                     # loose in SQL; size_pattern decides
        return db.or_(*[column.ilike(like) for column in columns])
    likes = {f"%{value}%", f"%{word_stem(value)}%"}
    ors = [column.ilike(like) for column in columns for like in likes]
    part = canonical_part_number(value)
    if any(column is PriceItem.cooper_part_number for column in columns) and len(part) >= 4 and re.search(r"\d", part) and re.search(r"[a-z]", part):
        # a part number typed with or without dashes
        squashed = db.func.lower(PriceItem.cooper_part_number)
        for ch in ("-", " ", "/", ".", "_"):
            squashed = db.func.replace(squashed, ch, "")
        ors.append(squashed.like(f"%{part}%"))
    return db.or_(*ors)


def rank_sheet_search(typed, items):
    """Best first for what was typed: the exact name (or Cooper part number), then names that start with it, then names that
    hold it, then the most of its words; confirmed items before Unconfirmed, priced before $0, shorter names first."""
    wanted = canonical_item_name(typed)
    words = wanted.split()
    part = canonical_part_number(typed)

    sizes = [size_pattern(value) for kind, value in search_terms(typed) if kind == "size"]
    stems = [canonical_item_name(word_stem(value)) for kind, value in search_terms(typed) if kind == "word"]

    def score(item):
        name = canonical_item_name(item.name)
        points = 0
        if sizes:
            text = f"{item.name} {item.specs_json or ''}"
            points += sum(400 for pattern in sizes if pattern.search(text))    # the size really is the one typed
        points += 10 * sum(1 for w in stems if w and w in name)
        if wanted and name == wanted:
            points += 1000
        elif wanted and name.startswith(wanted):
            points += 500
        elif wanted and wanted in name:
            points += 300
        if part and len(part) >= 4 and canonical_part_number(item.cooper_part_number) == part:
            points += 900
        have = set(name.split())
        points += 25 * sum(1 for w in words if w in have) + 5 * sum(1 for w in words if w in name)
        if item.category == UNCONFIRMED:
            points -= 60
        if not item.price or item.price <= 0:
            points -= 40
        return (-points, len(item.name), item.name)
    return sorted(items, key=score)


@app.route("/quoting/pricing/find.json")
@login_required
def find_pricing_items():
    """Pricing Sheet items (Unconfirmed included) and Services matching what was typed, for matching an item on a quote.
    Ranked (rank_sheet_search), so the item whose exact name was typed is first however many others share its words; items
    without a price are listed too (marked) so a typed name is never "not found"."""
    words = [w for w in re.split(r"\s+", request.args.get("q", "").strip()) if w][:8]
    if not words or not any(current_user.can(p) for p in ("view_quoting", "view_jobs", "view_services", "view_pricing")):
        return jsonify({"results": []})
    only_items = request.args.get("items") == "1" or not current_user.can("view_quoting")      # a job's materials: Pricing Sheet items only
    typed = " ".join(words)
    catalog = request.args.get("cooper") == "1" and current_user.can("view_quoting")          # 1.59.0: the quote's own search
    base = PriceItem.query.filter(PriceItem.active.is_(True))
    if not catalog:
        base = base.filter(PriceItem.category != UNCONFIRMED)    # confirmed items only, except where a person picks for a quote
    terms = search_terms(typed)
    columns = [PriceItem.name, PriceItem.cooper_part_number, PriceItem.category, PriceItem.specs_json]
    items = base
    market = request.args.get("market", "")
    services = services_for(market) if market in ("residential", "commercial") else Service.query     # 1.65.0: a quote's own kind
    for term in terms:
        items = items.filter(sheet_search_filter(term, columns))
        services = services.filter(sheet_search_filter(term, [Service.name, Service.category]) if term[0] == "word" else db.false())
    only_services = request.args.get("services") == "1" and current_user.can("view_quoting")
    found = [] if only_items else [{"id": f"s{s.id}", "name": s.name, "kind": "Service", "price": round(s.example_total, 2), "unit": s.example_quantity,
                                    "image": url_for("static", filename="uploads/services/" + s.drawing_filename) if s.drawing_is_picture else ""}
                                   for s in services.order_by(Service.name).limit(15 if only_services else 5).all()]
    if only_services:
        return jsonify({"results": found})
    part = canonical_part_number(typed)
    exact = base.filter(db.or_(db.func.lower(PriceItem.name) == typed.lower(), PriceItem.name.ilike(f"{typed}%"),
                               db.func.lower(PriceItem.cooper_part_number) == typed.lower(),
                               PriceItem.id.in_(db.session.query(SupplierPartNumber.price_item_id).filter(db.func.lower(SupplierPartNumber.part_number) == typed.lower())))
                        ).limit(50).all() if part else []
    pool = items.order_by(db.func.length(PriceItem.name)).limit(SEARCH_CANDIDATES).all()
    if not pool and len(terms) > 1:                          # no item holds every word: the ones holding the most of them
        conditions = [sheet_search_filter(term, columns) for term in terms]
        hits = sum(db.case((condition, 1), else_=0) for condition in conditions)
        pool = base.filter(db.or_(*conditions)).order_by(hits.desc(), db.func.length(PriceItem.name)).limit(SEARCH_CANDIDATES).all()
    sizes = [size_pattern(value) for kind, value in terms if kind == "size"]
    if sizes:                                                 # the size really is the one typed (SQL only narrowed it)
        pool = [item for item in pool if all(pattern.search(f"{item.name} {item.specs_json or ''}") for pattern in sizes)]
    rows = rank_sheet_search(typed, list(dict.fromkeys(exact + pool)))[:20]
    found += [{"id": str(i.id), "name": i.name, "kind": ("Cooper's catalog, not confirmed yet" if catalog else "Pricing Sheet (Unconfirmed)") if i.category == UNCONFIRMED else "Pricing Sheet",
               "price": round(i.price, 2), "unit": i.unit, "part": i.cooper_part_number, "no_price": not i.price or i.price <= 0,
               "labor": i.labor_hours_per_unit or 0, "profile": url_for("price_item_profile", item_id=i.id),
               "image": url_for("static", filename=i.image_path) if i.image_path else ""} for i in rows]
    watch = ask_cooper_for_pictures(rows[:8]) if only_items else ""      # what the dropdown shows without a picture: Cooper brings it
    return jsonify({"results": found, "picture_watch": watch})


MORE_MATCHES_PAGE = 8


@app.route("/quoting/pricing/pictures.json")
@login_required
def price_item_pictures():
    """The pictures of some Pricing Sheet items (for a page waiting on the office listener): {id: address or ''}."""
    if not any(current_user.can(p) for p in ("view_quoting", "view_services", "view_jobs", "view_pricing")):
        return jsonify({"pictures": {}})
    ids = [int(v) for v in request.args.get("ids", "").split(",") if v.strip().isdigit()][:200]
    rows = PriceItem.query.filter(PriceItem.id.in_(ids or [0])).all()
    return jsonify({"pictures": {str(item.id): url_for("static", filename=item.image_path) if item.image_path else "" for item in rows}})


@app.route("/quoting/pricing/more-like.json")
@login_required
def more_sheet_matches():
    """Show more like these (Needs a price): more Pricing Sheet items like the item asked for and like the suggestions already
    shown (the same kind of thing, other makes and styles), best first, 8 at a time, never one already shown."""
    if not (current_user.can("view_quoting") or current_user.can("view_pricing")):
        return jsonify({"results": [], "more": False})
    name = request.args.get("name", "")[:200]
    shown = {int(v) for v in request.args.get("shown", "").split(",") if v.strip().isdigit()}
    page = max(request.args.get("page", type=int) or 0, 0)
    found, seen = [], set(shown)
    seeds = [name] + [item.name for item in PriceItem.query.filter(PriceItem.id.in_(shown or {0})).all()]
    for seed in seeds:
        for score, item in sheet_matches(seed, limit=40):
            if item.id not in seen:
                seen.add(item.id); found.append((score, item))
    if len(found) < 24:                                    # looser: anything sharing the item's main words
        words = [w for w in _match_tokens(name) if w not in MATCH_WORD_FILLER and len(w) > 2][:3]
        if words:
            loose = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.price > 0,
                                           db.or_(*[PriceItem.name.ilike(f"%{w}%") for w in words])).order_by(PriceItem.category == UNCONFIRMED, PriceItem.name).limit(60).all()
            for item in loose:
                if item.id not in seen:
                    seen.add(item.id); found.append((0.0, item))
    found.sort(key=lambda row: (-row[0], row[1].category == UNCONFIRMED, row[1].name))
    chunk = found[:MORE_MATCHES_PAGE]
    watch = ask_cooper_for_pictures([item for score, item in chunk])
    return jsonify({"more": len(found) > MORE_MATCHES_PAGE, "page": page, "picture_watch": watch,
                    "results": [{"id": item.id, "name": item.name, "price": round(item.price, 2), "unit": item.unit, "part": item.cooper_part_number,
                                 "unconfirmed": item.category == UNCONFIRMED, "image": url_for("static", filename=item.image_path) if item.image_path else ""}
                                for score, item in chunk]})


@app.route("/quoting/pricing/items/<int:item_id>/confirm", methods=["POST"])
@login_required
def confirm_unconfirmed_item(item_id):
    """An Unconfirmed item (from Cooper's catalog) becomes a normal Pricing Sheet item in the chosen category."""
    check_csrf()
    item = db.get_or_404(PriceItem, item_id)
    category = " ".join(request.form.get("category", "").split())[:100] or "General"
    if item.category == UNCONFIRMED and category != UNCONFIRMED:
        item.category = category
        item.notes = (item.notes + f" · Confirmed by {current_user.username} {datetime.utcnow():%b %-d, %Y}")[:255]
        db.session.commit()
        flash(f"{item.name} is confirmed, in {category} on the Pricing Sheet.", "success")
    back = request.form.get("next", "")
    return redirect(back if back.startswith("/") and not back.startswith("//") else url_for("pricing_sheet"))


@app.route("/quotes/<int:quote_id>/use-prices", methods=["POST"])
@login_required
def use_quote_prices(quote_id):
    """The Needs a price panel's "Not needed": remove items the quote already covers. Prices are never typed here: an item
    gets its price only from a Pricing Sheet item (or a Service) it is matched to (use_sheet_item)."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "draft":
        flash("Only a draft quote can be changed here.", "error")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    removed = []
    one = request.form.get("remove", "")                    # 1.59.0: the item's own red Remove · not needed button
    for index in range(int(request.form.get("count", "0") or 0)):
        key = request.form.get(f"key_{index}", "").strip()
        if not key or not (request.form.get(f"skip_{index}") or one == str(index)):
            continue
        for option in quote.options:
            for line in list(option.lines):
                if line.is_missing and ((normalize_item_name(line.service_name) or f"line-{line.id}") == key or
                                        (not key.startswith("line-") and SequenceMatcher(None, normalize_item_name(line.service_name), key).ratio() >= .88)):
                    option.lines.remove(line)
                    db.session.delete(line)
        removed.append(request.form.get(f"name_{index}", "an item"))
    if removed:
        quote.messages.append(QuoteMessage(role="assistant", content="Not needed (already covered), removed from the quote: " + "; ".join(removed) + "."))
        flash("Removed: " + "; ".join(removed) + ".", "success")
    else:
        flash("Press Remove · not needed on an item the quote already covers, or match each item to a Pricing Sheet item.", "error")
    db.session.commit()
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + ("#needs-price" if quote.has_missing_pricing else ""))


def capture_manual_quote_edits(quote):
    snapshots = {}
    for option in quote.options:
        if not option.manually_edited:
            continue
        snapshots[option.tier] = {
            "title": option.title,
            "description": option.description,
            "bullets_json": option.bullets_json,
            "lines": [{
                "service_id": line.service_id,
                "price_item_id": line.price_item_id,
                "service_name": line.service_name,
                "example_quantity": line.example_quantity,
                "multiplier": line.multiplier,
                "unit_price": line.unit_price,
                "material_unit_price": line.material_unit_price,
                "labor_hours_per_unit": line.labor_hours_per_unit,
                "labor_rate_snapshot": line.labor_rate_snapshot,
                "manual_priced": line.manual_priced,
                "markup_pct": line.markup_pct or 0,
                "position": line.position,
            } for line in option.lines if line.manually_edited],
        }
    return snapshots


def serialize_quote_snapshot(quote):
    return json.dumps({
        "option_count": quote.option_count,
        "title": quote.title,
        "introduction": quote.introduction,
        "travel_minutes": round(quote.travel_minutes_snapshot or 0, 2),
        "travel_cost": round(quote.travel_cost_snapshot or 0, 2),
        "travel_origin": quote.travel_origin_snapshot,
        "travel_destination": quote.travel_destination_snapshot,
        "travel_method": quote.travel_method_snapshot,
        "options": [{
            "tier": option.tier,
            "title": option.title,
            "description": option.description,
            "bullets": option.bullets,
            "material_total": round(option.material_total, 2),
            "labor_hours": round(option.labor_hours, 4),
            "labor_total": round(option.labor_total, 2),
            "total": round(option.total, 2),
            "lines": [{"name": line.service_name, "quantity": line.multiplier, "material_unit_price": line.material_unit_price, "labor_hours_per_unit": line.labor_hours_per_unit, "total": round(line.total, 2)} for line in option.lines],
        } for option in quote.options],
    })


def restore_manual_quote_edits(quote, snapshots):
    for option in quote.options:
        snapshot = snapshots.get(option.tier)
        if not snapshot:
            continue
        option.title = snapshot["title"]
        option.description = snapshot["description"]
        option.bullets_json = snapshot["bullets_json"]
        option.manually_edited = True
        for generated_line in list(option.lines):
            option.lines.remove(generated_line)
            db.session.delete(generated_line)
        for saved in snapshot["lines"]:
            line = QuoteOptionService(service_id=saved["service_id"], price_item_id=saved["price_item_id"], service_name=saved["service_name"], example_quantity=saved["example_quantity"], position=len(option.lines))
            option.lines.append(line)
            line.service_name = saved["service_name"]
            line.example_quantity = saved["example_quantity"]
            line.multiplier = saved["multiplier"]
            line.unit_price = saved["unit_price"]
            line.material_unit_price = saved["material_unit_price"]
            line.labor_hours_per_unit = saved["labor_hours_per_unit"]
            line.labor_rate_snapshot = saved["labor_rate_snapshot"]
            line.markup_pct = saved.get("markup_pct") or 0
            line.manual_priced = saved["manual_priced"] or (saved["service_id"] is None and saved["price_item_id"] is None)
            line.manually_edited = True


@app.route("/quotes/<int:quote_id>/rework", methods=["POST"])
@login_required
def rework_quote(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "draft":
        flash("Only a draft quote can be reworked.", "error")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    if quote_needs_setup(quote):
        flash(SETUP_FIRST, "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    if not os.environ.get("OPENAI_API_KEY"):
        flash("Connect the OpenAI API before asking Caden to rework the quote.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    if caden_busy(quote):
        flash("Caden is still working on this quote. Wait for him to finish.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    manual_snapshots = capture_manual_quote_edits(quote)
    quote.messages.append(QuoteMessage(role="user", content=f"Rework all {quote.option_count} options now using the repaired Service and Pricing Sheet mappings plus every manual option edit recorded in this conversation. Preserve administrator-edited scope, quantities, material prices, labor decisions, titles, descriptions, and bullets unless I explicitly asked to replace them. Improve organization and homeowner-facing wording. Ask only if one remaining fact materially changes the entire scope."))
    db.session.commit()

    def rework(job, quote):
        try:
            result = build_ai_quote_response(job, quote)
            check_caden_run(quote)
            quote.messages.append(QuoteMessage(role="assistant", content=result.get("message", f"I reworked all {quote.option_count} options using the repaired pricing context.")))
            if result.get("ready"):
                notes, line_suggestions = apply_ai_quote_options(quote, result.get("options", []))
                remember_pricing_suggestions(quote, result.get("pricing_needed"), line_suggestions)
                after_caden_build(quote, result)
                if not quote.ai_snapshot_json:
                    quote.ai_snapshot_json = serialize_quote_snapshot(quote)
                restore_manual_quote_edits(quote, manual_snapshots)
                quote.title = plain_terms(result.get("quote_title", "")) or quote.title
                if not quote.proposal_saved_at:
                    quote.introduction = plain_terms(result.get("introduction", ""))
            else:
                questions = [item.strip() for item in result.get("questions", []) if item.strip()]
                if questions:
                    quote.messages.append(QuoteMessage(role="assistant", content="I need one answer before reworking the quote: " + questions[0]))
            db.session.commit()
        except CadenRetired:
            raise
        except Exception as exc:  # noqa: BLE001
            app.logger.exception("Quote rework failed")
            db.session.rollback()
            quote.messages.append(QuoteMessage(role="assistant", content=f"I could not rework the quote. {describe_ai_error(exc)} Your repaired pricing and existing draft remain saved."))
            db.session.commit()

    start_caden(quote, rework)
    flash(f"Caden is reworking all {quote.option_count} options. This page updates when he is done.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


@app.route("/quotes/<int:quote_id>/confirm", methods=["POST"])
@login_required
def confirm_quote(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "draft" or len(quote.options) != quote.option_count:
        flash(f"Generate all {quote.option_count} selected options before confirming the quote.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    if quote.has_missing_pricing:
        flash("Repair every missing price before confirming the quote.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    try:
        refresh_quote_travel(quote, force=True)
    except Exception as exc:
        db.session.commit()
        flash(f"The quote cannot be confirmed until travel pricing succeeds: {' '.join(str(exc).split())}", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    for option in quote.options:
        for line in option.lines:
            if line.manually_edited:
                continue
            if line.service:
                line.service_name = line.service.name
                line.example_quantity = line.service.example_quantity
                line.unit_price = line.service.example_total
                line.material_unit_price = line.service.material_total
                line.labor_hours_per_unit = line.service.labor_hours
                line.labor_rate_snapshot = get_labor_rate()
            elif line.price_item:
                line.service_name = line.price_item.name
                line.example_quantity = f"1 {line.price_item.unit}"
                line.material_unit_price = line.price_item.price
                line.labor_hours_per_unit = line.price_item.labor_hours_per_unit
                line.labor_rate_snapshot = get_labor_rate()
                line.unit_price = line.price_item.price + (line.price_item.labor_hours_per_unit * line.labor_rate_snapshot)
    quote.status = "confirmed"
    quote.confirmed_at = datetime.utcnow()
    quote.tax_rate_snapshot = quote_tax_rate()               # the client's prices keep this rate even if the Setting changes later
    if not quote.observations:
        db.session.commit()                                 # nothing held while the observations are written
        quote.observations_json = json.dumps(write_observations(quote))
    if quote.job.status not in {"approved", "scheduled", "active", "completed"}:
        back = quote.job.quote_presentation_at          # the day to go back with it (Pipeline, 1.68.0): set and still ahead -> Quote ready
        quote.job.status = "quote_scheduled" if back and back > to_local(datetime.utcnow()).replace(tzinfo=None) else "awaiting_decision"
    db.session.commit()
    flash(f"Quote version {quote.revision} confirmed and saved to the job.", "success")
    return redirect(url_for("quote_presentation", quote_id=quote.id))


@app.route("/quotes/<int:quote_id>/reopen", methods=["POST"])
@login_required
def reopen_quote(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "confirmed":
        flash("That quote is already open for editing.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    order = quote.job.material_order
    if order and order.quote_option and order.quote_option.quote_id == quote.id:
        flash("This version is tied to the customer's selected option and material order. Change the selected option before reopening it.", "error")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    other_drafts = Quote.query.filter(Quote.job_id == quote.job_id, Quote.status == "draft", Quote.id != quote.id).all()
    active_drafts = [draft for draft in other_drafts if draft.options or any(message.role == "user" for message in draft.messages)]
    if active_drafts:
        flash("This job already has a draft with work in it. Confirm that draft before reopening an older version.", "error")
        return redirect(url_for("job_detail", job_id=quote.job_id))
    for empty_draft in other_drafts:
        db.session.delete(empty_draft)
    quote.status = "draft"
    quote.confirmed_at = None
    quote.messages.append(QuoteMessage(role="assistant", content=f"Quote version {quote.revision} was reopened. Tell me what to change, edit any option directly, or use Rework quote with Caden."))
    if quote.job.status == "awaiting_decision":
        quote.job.status = "working_quote"
    db.session.commit()
    flash(f"Quote version {quote.revision} reopened for reworking. Its version number and existing options were preserved.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


@app.route("/quotes/<int:quote_id>/new-version", methods=["POST"])
@login_required
def new_quote_version(quote_id):
    """1.89.0: start the job's next version as a copy of this one, in Generate quote. Refused while the job has a draft with work in it
    (that one is the version being worked on)."""
    check_csrf()
    source = db.get_or_404(Quote, quote_id)
    working = [q for q in Quote.query.filter(Quote.job_id == source.job_id, Quote.status == "draft").all() if quote_has_work(q)]
    if working:
        flash(f"Quote version {working[0].revision} is still being worked on in Generate quote: confirm it first, then start the next version.", "error")
        return redirect(url_for("quote_assistant", job_id=source.job_id))
    if caden_busy(source):
        flash("Caden is still building that version. Wait for him to finish.", "error")
        return redirect(url_for("quote_assistant", job_id=source.job_id))
    quote = copy_quote_version(source)
    if source.job.status == "awaiting_decision":
        source.job.status = "working_quote"
    db.session.commit()
    flash(f"Quote version {quote.revision} started from version {source.revision}. Version {source.revision} is kept exactly as it was.", "success")
    return redirect(url_for("quote_assistant", job_id=source.job_id))


MEMORY_PICK = 3            # stored quotes Caden sees on a build, the ones most like the job
MEMORY_CHARS = 3500        # of each
MEMORY_LOOK = 400          # newest stored quotes compared
MEMORY_MIN_SHARED = 2      # words a stored quote shares with the job before it is shown
MEMORY_SKIP = set("the and for with from this that are was were will can our your you his her their its not but all any has have had into onto "
                  "out per new old one two three four five six use used need needs needed want wants please also just like about over under "
                  "home house job quote option options client customer work install installation installed".split())


def memory_words(*texts):
    words = set()
    for text in texts:
        for w in re.findall(r"[a-z0-9]+(?:/[0-9]+)?", str(text or "").lower()):
            if len(w) >= 3 and w not in MEMORY_SKIP and not w.isdigit():
                words.add(word_stem(w))
    return words


def quote_memory_parts(quote):
    """What a stored quote says: (title, request, produced, wording, words). Never a price."""
    job = quote.job
    asked = [m.content.strip() for m in sorted(quote.messages, key=lambda m: m.id or 0)
             if m.role == "user" and m.content and not m.content.startswith("Manual option edit")]
    request_text = "\n".join(filter(None, [f"Job: {job.title}" if job and job.title else "", f"Request: {job.description}" if job and job.description else "",
                                            *("Said: " + a for a in asked)]))[:4000]
    inspection = OnsiteInspection.query.filter_by(job_id=job.id).order_by(OnsiteInspection.updated_at.desc()).first() if job else None
    if inspection:
        seen = "; ".join(filter(None, [str(inspection.observations or "").strip(), str(inspection.client_priorities or "").strip()]))
        if seen:
            request_text = (request_text + "\nSite visit: " + seen)[:4500]
    produced, wording = [], []
    if quote.introduction:
        wording.append("Introduction: " + quote.introduction.strip())
    if getattr(quote, "scope_of_work", ""):
        wording.append("Scope of work: " + quote.scope_of_work.strip())
    for option in sorted(quote.options, key=lambda o: o.position or 0):
        rows = [f"  - {'%g' % (line.multiplier or 0)} × {line.service_name}{' (Service)' if line.service_id else ''}" for line in option.lines]
        produced.append(f"{option.tier} — {option.title}:\n" + "\n".join(rows or ["  (no lines)"]))
        said = [f"{option.tier} — {option.title}"]
        if option.description:
            said.append("  " + option.description.strip())
        said += ["  • " + b for b in option.bullets] + ["  • " + t for t in option.info_lines]
        wording.append("\n".join(said))
    if quote.exclusions:
        wording.append("Not included: " + "; ".join(quote.exclusions))
    title = ((quote.title or "") or (job.title if job else "") or f"Quote {quote.id}")[:200]
    words = memory_words(title, job.description if job else "", *asked, *(line.service_name for o in quote.options for line in o.lines))
    return title, request_text, "\n".join(produced)[:6000], "\n\n".join(wording)[:6000], " ".join(sorted(words))


def quote_memories_for(job, quote, text=""):
    """The stored quotes most like this job (same kind; sharing at least MEMORY_MIN_SHARED words), MEMORY_PICK at most. One query."""
    want = memory_words(getattr(job, "title", ""), getattr(job, "description", ""), text)
    if not want:
        return []
    rows = (QuoteMemory.query.filter(QuoteMemory.active.is_(True), QuoteMemory.kind == (getattr(quote, "kind", "") or "residential"),
                                     QuoteMemory.quote_id != getattr(quote, "id", 0))
            .order_by(QuoteMemory.updated_at.desc()).limit(MEMORY_LOOK).all())
    scored = [(len(want & set(r.words.split())), r) for r in rows]
    scored = [(n, r) for n, r in scored if n >= MEMORY_MIN_SHARED]
    scored.sort(key=lambda p: (-p[0], -(p[1].updated_at.timestamp() if p[1].updated_at else 0)))
    return [r for _, r in scored[:MEMORY_PICK]]


def memory_prompt(memories):
    if not memories:
        return ""
    blocks = []
    for r in memories:
        text = (f"STORED QUOTE — {r.title}\nWHAT WAS DESCRIBED:\n{r.request}\nWHAT WAS BUILT:\n{r.produced}\nWHAT THE CLIENT READ:\n{r.wording}"
                + (f"\nTHE OFFICE'S NOTE: {r.note}" if r.note else ""))
        blocks.append(text[:MEMORY_CHARS])
    return ("QUOTES THE OFFICE STORED IN MEMORY (finished quotes for jobs like this one: follow how they were scoped, which Services they used, "
            "how the tiers stepped up and how the client wording reads, and any note from the office. They are examples, not this job: "
            "use this job's own request and quantities, and never a price):\n" + "\n\n".join(blocks) + "\n")


@app.route("/quotes/<int:quote_id>/memory", methods=["POST"])
@login_required
def store_quote_memory(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    back = url_for("quote_presentation", quote_id=quote.id)
    if quote.status == "draft":
        flash("Save the quote first: only a saved quote can be stored in memory.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    remember_quote(quote, request.form.get("note", "").strip()[:2000])
    db.session.commit()
    flash("Stored in Caden's memory: he will see this quote as an example on jobs like it.", "success")
    return redirect(back)


def remember_quote(quote, note=None):
    """Store (or store again) a saved quote in Caden's memory. `note` None keeps the note it has."""
    title, request_text, produced, wording, words = quote_memory_parts(quote)
    row = QuoteMemory.query.filter_by(quote_id=quote.id).first()
    if row is None:
        row = QuoteMemory(quote_id=quote.id, stored_by_user_id=current_user.id, note="")
        db.session.add(row)
    row.kind = quote.kind or "residential"
    row.title, row.request, row.produced, row.wording, row.words = title, request_text, produced, wording, words
    if note is not None:
        row.note = note
    row.active = True
    row.stored_by_user_id = current_user.id
    row.updated_at = datetime.utcnow()
    return row


# 1.91.0 (the user, Dec 14, 2026: "Add a way to see recently quoted and add a "reviewed" option for quotes so that in the dashboard saved quotes can
# be shown as needing reviewed. Reviewed quotes that need scheduled go on a separate spot as well. All quotes marked reviewed automatically get
# stored in memory ... if there is any quotes being presented scheduled that day they show up individually on the dashboard").
QUOTE_STAGE_STATUSES = ("new_request", "review_scheduled", "working_quote", "quote_scheduled", "awaiting_decision")   # still being quoted / presented
TO_SCHEDULE_STATUSES = ("new_request", "review_scheduled", "working_quote", "quote_scheduled")                       # not presented yet
RECENT_QUOTES = 60
DASHBOARD_ROWS = 25


def _safe_back(default):
    back = request.form.get("back", "")
    return back if back.startswith("/") and not back.startswith("//") else default


@app.route("/quotes/<int:quote_id>/reviewed", methods=["POST"])
@login_required
def mark_quote_reviewed(quote_id):
    """A saved quote marked reviewed: noted who and when, and stored in Caden's memory (its note kept)."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    back = _safe_back(url_for("quote_presentation", quote_id=quote.id))
    if quote.status != "confirmed":
        flash("Only a saved quote can be marked reviewed.", "error")
        return redirect(back)
    quote.reviewed_at = datetime.utcnow()
    quote.reviewed_by_user_id = current_user.id
    remember_quote(quote)
    db.session.commit()
    flash(f"Quote version {quote.revision} for {quote.job.client.full_name if quote.job.client else quote.job.title} is reviewed and stored in Caden's memory.", "success")
    return redirect(back)


@app.route("/quotes/<int:quote_id>/unreviewed", methods=["POST"])
@login_required
def unmark_quote_reviewed(quote_id):
    """Take the reviewed mark off (it stays in Caden's memory: the presentation's Stop using it as an example takes it out)."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    quote.reviewed_at = None
    quote.reviewed_by_user_id = None
    db.session.commit()
    flash(f"Quote version {quote.revision} needs reviewing again.", "success")
    return redirect(_safe_back(url_for("quote_presentation", quote_id=quote.id)))


@app.route("/quotes/<int:quote_id>/presentation-day", methods=["POST"])
@login_required
def set_presentation_day(quote_id):
    """The day and time to present a reviewed quote (Job.quote_presentation_at, kept as typed like the job form); a job not presented yet moves
    to Quote ready on the Pipeline."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    job = quote.job
    when, error = parse_optional_datetime(request.form.get("when", ""), "The presentation day")
    if error or when is None:
        flash(error or "Pick the day and time to present the quote.", "error")
        return redirect(_safe_back(url_for("dashboard")))
    job.quote_presentation_at = when
    if job.status in TO_SCHEDULE_STATUSES:
        job.status = "quote_scheduled"
    db.session.commit()
    flash(f"Presenting quote version {quote.revision} to {job.client.full_name if job.client else job.title} on {when.strftime('%A, %B %-d at %-I:%M %p')}.", "success")
    return redirect(_safe_back(url_for("dashboard")))


def _newest_saved(quotes):
    """Of saved quotes, only each job's newest version (a later version with work in it makes one older)."""
    return [q for q in quotes if newest_version(q) is None]


def dashboard_quotes():
    """The dashboard's quotes: saved ones still to review, reviewed ones with no day to present them, and today's presentations.
    Only jobs still being quoted or presented; each job's newest version; a few rows each."""
    today = pa_today()
    start = datetime.combine(today, datetime.min.time())
    base = (Quote.query.join(Job, Quote.job_id == Job.id).options(db.contains_eager(Quote.job))
            .filter(Quote.status == "confirmed", Job.archived_at.is_(None)))
    review = _newest_saved(base.filter(Quote.reviewed_at.is_(None), Job.status.in_(QUOTE_STAGE_STATUSES))
                           .order_by(Quote.confirmed_at.desc()).limit(DASHBOARD_ROWS * 2).all())[:DASHBOARD_ROWS]
    schedule = _newest_saved(base.filter(Quote.reviewed_at.isnot(None), Job.status.in_(TO_SCHEDULE_STATUSES),
                                         db.or_(Job.quote_presentation_at.is_(None), Job.quote_presentation_at < start))
                             .order_by(Quote.reviewed_at.desc()).limit(DASHBOARD_ROWS * 2).all())[:DASHBOARD_ROWS]
    jobs = (Job.query.filter(Job.archived_at.is_(None), Job.quote_presentation_at >= start, Job.quote_presentation_at < start + timedelta(days=1))
            .order_by(Job.quote_presentation_at).all())
    newest = {}
    if jobs:
        for q in (Quote.query.filter(Quote.job_id.in_([j.id for j in jobs]), Quote.status == "confirmed")
                  .order_by(Quote.revision.desc(), Quote.id.desc()).all()):
            newest.setdefault(q.job_id, q)
    presenting = [{"job": j, "quote": newest.get(j.id)} for j in jobs]
    return {"review": review, "schedule": schedule, "presenting": presenting, "today": today}


@app.route("/quotes/recent")
@login_required
def recent_quotes():
    """Recently quoted: the newest saved quotes, with whether each was reviewed and when it is being presented."""
    show = request.args.get("show", "")
    query = Quote.query.join(Job, Quote.job_id == Job.id).options(db.contains_eager(Quote.job)).filter(Quote.status == "confirmed")
    if show == "review":
        query = query.filter(Quote.reviewed_at.is_(None))
    elif show == "reviewed":
        query = query.filter(Quote.reviewed_at.isnot(None))
    quotes = query.order_by(Quote.confirmed_at.desc(), Quote.id.desc()).limit(RECENT_QUOTES).all()
    names = dict(db.session.query(User.id, User.username).filter(User.id.in_({q.reviewed_by_user_id for q in quotes if q.reviewed_by_user_id} or {0})).all())
    return render_template("quotes_recent.html", quotes=quotes, show=show, reviewers=names)


@app.route("/quotes/<int:quote_id>/memory/forget", methods=["POST"])
@login_required
def forget_quote_memory(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    row = QuoteMemory.query.filter_by(quote_id=quote.id).first()
    if row is not None and row.active:
        row.active = False                       # kept, never deleted; Store in memory brings it back
        row.updated_at = datetime.utcnow()
        db.session.commit()
        flash("Caden no longer uses this quote as an example.", "success")
    return redirect(url_for("quote_presentation", quote_id=quote.id))


@app.route("/quotes/<int:quote_id>")
@login_required
def quote_presentation(quote_id):
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "confirmed":
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    view = request.args.get("view", "with-pricing")
    if view not in {"with-pricing", "without-pricing"}:
        view = "with-pricing"
    show_obs = request.args.get("obs", "1") != "0"
    memory = QuoteMemory.query.filter_by(quote_id=quote.id).first()
    return render_template("quote_presentation.html", quote=quote, show_pricing=view == "with-pricing", view=view, show_obs=show_obs, memory=memory)


def set_typed_price(option, price):
    """A final price typed for an option: kept only when it differs from what the lines add up to (the box shows that total,
    so saving it unchanged is no typed price), with that total, so a later change to a line lets the lines lead again."""
    lines = round(option.lines_total, 2)
    if price is None or abs(price - lines) < 0.005:
        option.manual_total_override = None; option.manual_total_base = None
    else:
        option.manual_total_override = price; option.manual_total_base = option.lines_total


def typed_price_base_once():
    """1.63.1: prices typed before 1.63.1 have no base. On a sent quote they keep their number (base = the lines now) unless they
    equal the lines (then they were never really typed); on a reopened draft they go, so the draft's total is its lines.
    Runs once (Setting typed_price_base_once)."""
    if db.session.get(CompanySetting, "typed_price_base_once"):
        return
    for option in QuoteOption.query.filter(QuoteOption.manual_total_override.isnot(None), QuoteOption.manual_total_base.is_(None)).all():
        if option.quote.status == "draft":          # a reopened quote is being reworked from its lines: the old typed price goes
            option.manual_total_override = None
            continue
        set_typed_price(option, option.manual_total_override)
        if option.manual_total_override is not None:
            option.manual_total_base = option.lines_total
    db.session.add(CompanySetting(key="typed_price_base_once", value=datetime.utcnow().isoformat()))
    db.session.commit()


@app.route("/quote-options/<int:option_id>/lines-price", methods=["POST"])
@login_required
def use_lines_price(option_id):
    """Drop a typed final price: the option's total is what its lines add up to."""
    check_csrf()
    option = db.get_or_404(QuoteOption, option_id)
    option.manual_total_override = None; option.manual_total_base = None
    db.session.commit()
    flash(f"The {option.tier} option's price is what its lines add up to: ${option.total:,.2f}.", "success")
    return redirect(url_for("quote_assistant", job_id=option.quote.job_id) + f"#option-{option.id}")


@app.route("/quotes/<int:quote_id>/manual-edit", methods=["GET", "POST"])
@login_required
def edit_saved_quote(quote_id):
    quote = db.get_or_404(Quote, quote_id)
    if quote.status != "confirmed":
        flash("Use the live quote editor while this quote is still a draft.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    if request.method == "POST":
        check_csrf()
        title = request.form.get("quote_title", "").strip()
        if not title:
            flash("The quote title is required.", "error")
            return redirect(url_for("edit_saved_quote", quote_id=quote.id))
        quote.title = title
        quote.introduction = request.form.get("quote_introduction", "").strip()
        if "quote_scope_of_work" in request.form:       # 1.67.0
            quote.scope_of_work = request.form.get("quote_scope_of_work", "").strip()
        if "quote_exclusions" in request.form:          # 1.66.0
            save_exclusions(quote, request.form.get("quote_exclusions", ""))
        presented, followed = same_line_edits(quote, request.form)
        try:
            names = set()
            for option in quote.options:
                tier = " ".join(request.form.get(f"option_tier_{option.id}", option.tier).split())[:30]
                if not tier:
                    raise ValueError(f"The {option.tier} option needs a name (Economy, Gold, Platinum…).")
                if tier.lower() in names:
                    raise ValueError(f"Two options are both named {tier}: give each option its own name.")
                names.add(tier.lower()); option.tier = tier
                option_title = request.form.get(f"option_title_{option.id}", "").strip()
                if not option_title:
                    raise ValueError(f"The {option.tier} option title is required.")
                final_price = float(request.form.get(f"option_price_{option.id}", ""))
                if final_price < 0:
                    raise ValueError("Option prices cannot be negative.")
                option.title = option_title
                option.description = request.form.get(f"option_description_{option.id}", "").strip()
                bullet_values = presented[option.id]
                bullets = [line for line in (professionalize_scope_bullet(value) for value in bullet_values) if line]
                option.bullets_json = json.dumps(bullets)
                set_typed_price(option, final_price)
                option.manually_edited = True
            found = [line.strip(" -•") for line in request.form.get("observations_found", "").splitlines() if line.strip(" -•")]
            plan = [line.strip(" -•") for line in request.form.get("observations_plan", "").splitlines() if line.strip(" -•")]
            if "observations_found" in request.form:
                quote.observations_json = json.dumps({"found": found[:12], "plan": plan[:12]})
        except (TypeError, ValueError) as exc:
            db.session.rollback()
            flash(str(exc) or "Enter a valid non-negative final price for every option.", "error")
            return redirect(url_for("edit_saved_quote", quote_id=quote.id))
        then = request.form.get("then", "")
        added = None
        if then.startswith("remove-"):
            target = next((o for o in quote.options if then == f"remove-{o.id}"), None)
            if target is None:
                abort(404)
            name = target.tier
            why = remove_quote_option(target)
            if why:
                db.session.rollback()
                flash(f"{name} was not removed: {why}.", "error")
                return redirect(url_for("edit_saved_quote", quote_id=quote.id) + f"#option-{target.id}")
            db.session.commit()
            flash(f"Saved your changes and removed {name}.", "success")
            return redirect(url_for("edit_saved_quote", quote_id=quote.id))
        if then == "add" or then.startswith("duplicate-"):
            if len(quote.options) >= MAX_OPTIONS:
                db.session.rollback()
                flash(f"A quote has at most {MAX_OPTIONS} options.", "error")
                return redirect(url_for("edit_saved_quote", quote_id=quote.id))
            source = next((o for o in quote.options if then == f"duplicate-{o.id}"), None)
            if then != "add" and source is None:
                abort(404)
            added = duplicate_quote_option(source) if source else add_blank_option(quote)
        db.session.commit()
        if added:
            flash(f"Saved your changes and added {added.tier}: change its name, line items and price, then Save.", "success")
            return redirect(url_for("edit_saved_quote", quote_id=quote.id) + f"#option-{added.id}")
        flash(f"Saved manual wording and pricing for quote version {quote.revision}.", "success")
        if followed:
            flash("The same line item was also changed on " + ", ".join(followed) + ".", "success")
        return redirect(url_for("quote_presentation", quote_id=quote.id))
    return render_template("quote_manual_edit.html", quote=quote)


def _same_text(text):
    return " ".join(str(text or "").split())


def same_line_edits(quote, form):
    """1.84.0 (the user, Dec 11, 2026: "if i edit a line item that is the exact same as another line item on 4 options, edit those ones too"):
    each option's presented line items as posted, with an edit carried to the other options. Every box posts what it said when the page
    opened (option_bullets_was_<id>[]); a line changed on one option (not emptied) changes the exact same line on every other option where
    it is still as it was. A line changed two different ways is left as typed on each. Returns ({option id: lines}, [option names also changed]).
    1.84.2 (the user, Dec 11, 2026: "that should be a check box"): only when the form ticks same_line_spread; else each option keeps what was typed."""
    posted, edits = {}, {}
    spread = bool(form.get("same_line_spread"))
    for option in quote.options:
        values = form.getlist(f"option_bullets_{option.id}[]")
        was = form.getlist(f"option_bullets_was_{option.id}[]")
        rows = list(zip(values, was)) if len(was) == len(values) else [(v, None) for v in values]
        posted[option.id] = rows
        for value, before in rows:
            if spread and before and _same_text(before) and _same_text(value) and _same_text(value) != _same_text(before):
                edits.setdefault(_same_text(before), set()).add((option.id, value.strip()))
    lines, followed = {}, []
    for option in sorted(quote.options, key=lambda o: o.position):
        out = []
        for value, before in posted[option.id]:
            key = _same_text(before)
            made = edits.get(key) if key and _same_text(value) == key else None
            changes = {new for owner, new in made or () if owner != option.id}
            if len({_same_text(n) for n in changes}) == 1:
                value = changes.pop()
                if option.tier not in followed:
                    followed.append(option.tier)
            out.append(value)
        lines[option.id] = out
    return lines, followed


def unused_tier_name(quote, wanted):
    """wanted, or wanted 2, wanted 3… : a name no other option on the quote has (30 characters at most)."""
    taken = {o.tier.lower() for o in quote.options}
    name, n = wanted[:30], 2
    while name.lower() in taken:
        suffix = f" {n}"; name = wanted[:30 - len(suffix)] + suffix; n += 1
    return name


def _copy_row(row, **changes):
    """A new row of the same table with every column copied but its id and the ones given."""
    cls = type(row)
    values = {c.key: getattr(row, c.key) for c in cls.__mapper__.column_attrs if c.key != "id"}
    values.update(changes)
    return cls(**values)


def _place_option(quote, option, after=None):
    """Put option right after `after` (else at the top) and number every option's position again; option_count follows."""
    ordered = [o for o in sorted(quote.options, key=lambda o: o.position) if o is not option]
    ordered.insert(ordered.index(after) + 1 if after in ordered else len(ordered), option)
    for position, row in enumerate(ordered):
        row.position = position
    if option not in quote.options:
        quote.options.append(option)
    quote.option_count = len(ordered)


def duplicate_quote_option(source):
    """1.64.0: a copy of an option (name, wording, presented line items, its priced lines and their parts, a typed price),
    placed right above it, named "<tier> 2", to change by hand."""
    quote = source.quote
    copy = _copy_row(source, quote_id=None, tier=unused_tier_name(quote, source.tier), manually_edited=True)
    for line in source.lines:
        new_line = _copy_row(line, option_id=None)
        for part in line.parts:
            new_line.parts.append(_copy_row(part, line_id=None))
        copy.lines.append(new_line)
    _place_option(quote, copy, after=source)
    db.session.flush()
    return copy


def option_held(option):
    """Why this option may not be removed ('' when it may): the client's agreement or the job's material order is on it."""
    if JobAgreement.query.filter_by(quote_option_id=option.id).first():
        return "the client's agreement is on this option"
    if JobMaterialOrder.query.filter_by(quote_option_id=option.id).first():
        return "the job's material order was made from this option"
    return ""


def remove_quote_option(option):
    """1.77.0 (the user, Dec 11, 2026: "i want to be able to remove an option during the quote editing"): the option and its lines go;
    the others are numbered again. Never the last option, never one the client agreed to. Returns '' or why not."""
    quote = option.quote
    if len(quote.options) <= MIN_OPTIONS:
        return "a quote keeps at least one option"
    why = option_held(option)
    if why:
        return why
    rest = sorted((o for o in quote.options if o is not option), key=lambda o: o.position)
    db.session.delete(option)
    db.session.flush()
    db.session.expire(quote, ["options"])
    for position, row in enumerate(rest):
        row.position = position
    quote.option_count = len(rest)
    db.session.flush()
    return ""


def add_blank_option(quote):
    """1.64.0: an empty option at the top of the quote (no lines, no line items), to fill in by hand."""
    option = QuoteOption(tier=unused_tier_name(quote, "New option"), title="New option", description="", bullets_json="[]", manually_edited=True)
    _place_option(quote, option)
    db.session.flush()
    return option


BEAUTIFY_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["lines"],
                   "properties": {"lines": {"type": "array", "items": {"type": "string"}}}}
BEAUTIFY_RULES = """Rewrite each line item of a homeowner's electrical proposal so it reads professional, simple and never confusing:
- Start each line with the scope phrase that fits what it is: "Turnkey installation of …" (a complete new install we supply, wire and
  finish), "Premium installation of …" (an upgraded product), "Professional replacement of …" (old swapped for new), "Detailed
  upgrade of …" (improving what is there), "Complete inspection and testing of …" (checking). Something that is not an action
  (a permit, a protection, a warranty, an add-on) is named plainly: "Electrical permit and township inspection".
- Plain words a homeowner understands: no trade names or acronyms (GFCI = water-protection receptacle, AFCI = fire-protection breaker,
  SPD = whole-home surge protector, Romex/NM = new wiring, load center = electrical panel), no part numbers, no prices, no wire sizes.
- One thing per line, 3 to 12 words, no period at the end, no doubled words, never "installation of and install".
- Keep exactly the same items, in the same order, with the same quantities and rooms; never add, drop or merge a line.
Return exactly as many lines as you were given."""


def beautify_lines(lines, context=""):
    """Line items rewritten in the proposal's professional wording (same count and order). Falls back to the rule-based
    clean-up (professionalize_scope_bullet) when the assistant is not connected or answers with a different number."""
    lines = [str(line or "").strip() for line in lines][:40]
    tidy = [professionalize_scope_bullet(line) or line for line in lines]
    if not lines or OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        return tidy, "rules"
    try:
        response = ask_quote_model(OpenAI(max_retries=0), instructions=BEAUTIFY_RULES + ("\n\nAbout this option: " + context[:600] if context else ""),
                                   input=json.dumps({"lines": lines}), timeout=45,
                                   text={"format": {"type": "json_schema", "name": "powerhouse_beautify", "schema": BEAUTIFY_SCHEMA, "strict": True}})
        found = (_json_or_none(response) or {}).get("lines")
    except Exception:  # noqa: BLE001
        app.logger.exception("Beautify failed; using the rule-based wording")
        return tidy, "rules"
    if not isinstance(found, list) or len(found) != len(lines) or not all(isinstance(x, str) and x.strip() for x in found):
        return tidy, "rules"
    cleaned = []
    for original, line in zip(lines, found):
        line = plain_terms(re.sub(r"\s+", " ", line).strip(" .;"))
        cleaned.append(line if line and not wording_problem(line) else (professionalize_scope_bullet(original) or original))
    return cleaned, "ai"


@app.route("/quotes/<int:quote_id>/beautify", methods=["POST"])
@login_required
def beautify_quote_lines(quote_id):
    """Manual edit -> Beautify: the line items as typed on the page, rewritten (nothing is saved until Save is pressed)."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    lines = request.form.getlist("lines[]")
    context = " · ".join(request.form.get(k, "")[:200] for k in ("tier", "title", "description") if request.form.get(k))
    rewritten, how = beautify_lines([str(x) for x in lines if str(x).strip()], context)
    return jsonify({"lines": rewritten, "how": how})


# ---------------- Payment terms, invoices and the client's link (1.57.0) ----------------
BUSINESS_NAME = "Power House Electrical Solutions"


def billing_setting(key, default=""):
    row = db.session.get(CompanySetting, "billing_" + key)
    return row.value if row and row.value is not None else default


def put_billing_setting(key, value, commit=True):
    row = db.session.get(CompanySetting, "billing_" + key) or CompanySetting(key="billing_" + key)
    row.value = value if isinstance(value, str) else json.dumps(value, default=str)
    db.session.add(row)
    if commit:
        db.session.commit()


def billing_secret(key):
    stored = billing_setting(key)
    if not stored:
        return ""
    try:
        return supplier_cipher().decrypt(stored.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def put_billing_secret(key, value, commit=True):
    put_billing_setting(key, supplier_cipher().encrypt(value.encode("utf-8")).decode("ascii") if value else "", commit)


def gmail_ready():
    return bool(billing_setting("google_client_id") and billing_secret("google_tokens") and billing_setting("gmail_address"))


def stripe_ready():
    return bool(billing_secret("stripe_secret"))


def check_instructions():
    return billing_setting("check_instructions") or (
        f"Make your check payable to {BUSINESS_NAME}. Hand it to your electrician, or mail it to {get_dispatch_address()}. "
        "Please write your job number on the check.")


def send_client_email(to, subject, text):
    """One email to a client from the connected Gmail mailbox. Returns (sent, why_not). Never raises."""
    to = (to or "").strip()
    if not to or "@" not in to:
        return False, "The client has no email address: copy the link and send it to them yourself."
    if not gmail_ready():
        return False, "Gmail is not connected (Settings → Invoices & payments): copy the link and send it yourself."
    try:
        tokens = json.loads(billing_secret("google_tokens") or "{}")
        access, fresh = billing.google_access(billing_setting("google_client_id"), billing_secret("google_client_secret"), tokens)
        if fresh != tokens:
            put_billing_secret("google_tokens", json.dumps(fresh), commit=False)
        billing.gmail_send(access, billing_setting("gmail_address"), billing_setting("business_name") or BUSINESS_NAME, to, subject, text)
        return True, ""
    except billing.BillingError as exc:
        return False, str(exc)[:290]
    except Exception:  # noqa: BLE001
        app.logger.exception("Sending a client email failed")
        return False, "The email could not be sent; copy the link and send it yourself."


def public_url(endpoint, **values):
    """A full address for a client or Stripe: https on the live site (PythonAnywhere serves it behind https)."""
    local = has_request_context() and request.host.split(":")[0] in ("127.0.0.1", "localhost")
    return url_for(endpoint, _external=True, **({} if local else {"_scheme": "https"}), **values)


app.jinja_env.globals["public_url"] = lambda endpoint, **values: public_url(endpoint, **values)


def agreement_link(agreement):
    return public_url("client_agreement", token=agreement.token)


def email_invoice(invoice):
    """Email one due invoice (with its pay link) to the client; keeps when and to whom, or why not."""
    job = invoice.job
    ag = invoice.agreement
    who = job.client.first_name or job.client.full_name
    if invoice.is_financing:
        body = (f"Hi {who},\n\nThank you for choosing {BUSINESS_NAME}. Your job \"{job.title}\" (${ag.total:,.2f}) is on "
                f"6 months interest-free financing. We will contact you to set up the financing. You can see your quote and "
                f"terms here:\n\n{agreement_link(ag)}\n\nThank you,\n{BUSINESS_NAME}")
    else:
        body = (f"Hi {who},\n\nHere is invoice {invoice.number} for \"{job.title}\": {invoice.label}, ${invoice.amount:,.2f}.\n\n"
                f"See your quote, your payment terms and pay (check or credit card) here:\n\n{agreement_link(ag)}\n\n"
                f"Thank you,\n{BUSINESS_NAME}")
    sent, why = send_client_email(job.client.email, f"Invoice {invoice.number} — {job.title}", body)
    invoice.sent_to = job.client.email if sent else ""
    invoice.sent_at = datetime.utcnow() if sent else invoice.sent_at
    invoice.send_note = "" if sent else why
    return sent, why


def email_approval_request(ag):
    job = ag.job
    body = (f"Hi {job.client.first_name or job.client.full_name},\n\nYour quote for \"{job.title}\" is ready. Please look it over "
            f"and approve it here:\n\n{agreement_link(ag)}\n\nTotal: ${ag.total:,.2f} · Payment terms: {ag.terms_words}\n\n"
            f"Thank you,\n{BUSINESS_NAME}")
    sent, why = send_client_email(job.client.email, f"Please approve your quote — {job.title}", body)
    ag.link_sent_at = datetime.utcnow() if sent else ag.link_sent_at
    ag.link_note = "" if sent else why
    return sent, why


def make_invoices(ag):
    """The terms' installments as invoices (once per agreement version): those due on approval become due (the office sends them);
    the rest wait (milestone: the office sends it; completion: when the job is marked Completed). Returns the notes."""
    notes = []
    if ag.live_invoices:
        return notes
    rows = billing.schedule(ag.terms_key, ag.total, ag.milestone)
    used = len(ag.job.invoices)
    for index, row in enumerate(rows):
        invoice = JobInvoice(job=ag.job, agreement=ag, number=f"{ag.job.job_number or ag.job.id}-{used + index + 1}", label=row["label"],
                             when=row["when"], when_words=row["when_words"], amount=row["amount"], position=used + index,
                             status="due" if row["when"] == "approval" else "pending",
                             due_at=datetime.utcnow() if row["when"] == "approval" else None)
        db.session.add(invoice)
    db.session.flush()
    for invoice in ag.live_invoices:
        if invoice.status == "due":           # never emailed by itself (the user, Dec 10, 2026): the office presses Send it
            notes.append(f"Invoice {invoice.number} is due. Nothing was emailed: press Send it on the job when you're ready.")
    return notes


def invoices_on_completion(job):
    """The job is done: its on-completion invoices become due and are emailed. Returns the notes."""
    notes = []
    for invoice in job.invoices:
        if invoice.status == "pending" and invoice.when == "completion" and invoice.agreement.is_approved:
            invoice.status = "due"            # due, never emailed by itself: the office presses Send it
            invoice.due_at = invoice.due_at or datetime.utcnow()
            notes.append(f"Invoice {invoice.number} is due. Nothing was emailed: press Send it on the job when you're ready.")
    return notes


def mark_invoice_paid(invoice, method, note=""):
    if invoice.status == "paid":
        return
    invoice.status = "paid"
    invoice.paid_at = datetime.utcnow()
    invoice.paid_method = method
    invoice.paid_note = note[:300]


@app.route("/jobs/<int:job_id>/terms", methods=["POST"])
@login_required
def save_job_terms(job_id):
    """The accepted option's payment terms, extra line items and how the client approved. Verbal: approved now (the deposit
    invoice is made and emailed). Client consent: the approval link is emailed. Either way the link can be copied."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    option = job.material_order.quote_option if job.material_order else None
    if option is None:
        flash("Select the option the customer chose first.", "error")
        return redirect(url_for("job_detail", job_id=job.id))
    key = request.form.get("terms_key", "")
    approval = request.form.get("approval", "")
    milestone = request.form.get("milestone", "").strip()[:200]
    if key not in billing.TERMS or approval not in ("verbal", "consent"):
        flash("Pick the payment terms and how the client approved.", "error")
        return redirect(url_for("job_detail", job_id=job.id) + "#terms")
    if key == "33_33_33" and not milestone:
        flash("Type when the middle 33% is due (for example: after the rough-in inspection).", "error")
        return redirect(url_for("job_detail", job_id=job.id) + "#terms")
    extras = []
    for text, amount in zip(request.form.getlist("extra_text[]"), request.form.getlist("extra_amount[]")):
        text = text.strip()[:300]
        if text:
            value = _num(amount, 0) or 0
            extras.append({"text": text, "amount": round(value, 2)})
    ag = job.agreement
    if ag is not None and any(i.status == "paid" for i in ag.invoices):
        flash("A payment is already in on these terms, so they can no longer change. Mark the rest paid or talk to the office.", "error")
        return redirect(url_for("job_detail", job_id=job.id) + "#terms")
    if ag is None:
        ag = JobAgreement(job=job, token=secrets.token_urlsafe(24), created_by_user_id=current_user.id)
        db.session.add(ag)
    changed = (ag.quote_option_id != option.id or ag.terms_key != key or ag.milestone != milestone or ag.approval != approval
               or ag.extras != extras)
    ag.quote_option = option
    ag.terms_key, ag.milestone, ag.approval = key, milestone, approval
    ag.extras_json = json.dumps(extras)
    ag.notes = request.form.get("notes", "").strip()[:3000]
    ag.option_total = round(option.client_total, 2)
    ag.total = round(ag.option_total + sum(e["amount"] for e in extras), 2)
    notes = []
    if changed:
        for invoice in ag.invoices:
            if invoice.status in ("pending", "due"):
                invoice.status = "void"          # the terms changed: their old invoices are void, never deleted
        if approval == "consent":
            ag.approved_at = None; ag.approved_name = ""; ag.approved_ip = ""
    db.session.flush()
    if ag.is_approved:
        if approval == "verbal" and not ag.approved_at:
            ag.approved_at = datetime.utcnow(); ag.approved_name = f"Verbal approval, taken by {current_user.username}"
        notes += make_invoices(ag)
    elif changed or not ag.link_sent_at:
        notes.append("Nothing was emailed: press Email the approval link when you're ready, or copy the link.")
    db.session.commit()
    flash(" ".join(["Saved the payment terms."] + notes), "success")
    return redirect(url_for("job_detail", job_id=job.id) + "#terms")


@app.route("/jobs/<int:job_id>/approval-link/send", methods=["POST"])
@login_required
def send_approval_link(job_id):
    """The office emails the approval link (never by itself)."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    ag = job.agreement
    if ag is None or ag.is_approved:
        flash("There is no approval waiting on this job.", "error")
        return redirect(url_for("job_detail", job_id=job.id) + "#terms")
    sent, why = email_approval_request(ag)
    db.session.commit()
    flash(f"The approval link was emailed to {job.client.email}." if sent else f"The approval link was not emailed: {why}", "success" if sent else "error")
    return redirect(url_for("job_detail", job_id=job.id) + "#terms")


@app.route("/jobs/<int:job_id>/invoices/<int:invoice_id>/send", methods=["POST"])
@login_required
def send_job_invoice(job_id, invoice_id):
    """Send (or send again) one invoice: a milestone invoice becomes due here."""
    check_csrf()
    invoice = db.get_or_404(JobInvoice, invoice_id)
    if invoice.job_id != job_id or invoice.status in ("paid", "void") or not invoice.agreement.is_approved:
        flash("That invoice cannot be sent.", "error")
        return redirect(url_for("job_detail", job_id=job_id) + "#terms")
    invoice.status = "due"
    invoice.due_at = invoice.due_at or datetime.utcnow()
    sent, why = email_invoice(invoice)
    db.session.commit()
    flash(f"Invoice {invoice.number} emailed to {invoice.sent_to}." if sent else f"Invoice {invoice.number} is due, but it was not emailed: {why}",
          "success" if sent else "error")
    return redirect(url_for("job_detail", job_id=job_id) + "#terms")


# ---------------- Getting paid, and asking for a review (1.70.0) ----------------
# The user's notes (Dec 10, 2026): "a way to easily see when jobs are awaiting second payment", "payment options are a checkbox for
# the technician on site", "If someone doesnt pay - invoice is past due texts, call, mail a letter. Easily done", "Find a way to ask for
# a google review". And: "dont ever do anything automatically like email customer ... always require approval". So this page only
# shows what needs doing and drafts the words; every email goes when a person presses Send, a text is sent from the person's own phone,
# a letter is printed and mailed by hand, and each is logged (PaymentFollowUp).

PAST_DUE_DAYS = 14
REVIEW_DAYS = 90                         # completed jobs this recent are offered for a review request
FOLLOW_KINDS = {"email": "Emailed a reminder", "text": "Texted", "call": "Called", "letter": "Mailed a letter",
                "onsite": "Collected on site", "review": "Asked for a review"}


def past_due_days():
    row = db.session.get(CompanySetting, "past_due_days")
    try:
        return min(max(int(row.value), 1), 120) if row and row.value else PAST_DUE_DAYS
    except ValueError:
        return PAST_DUE_DAYS


DEFAULT_REVIEW_URL = "https://search.google.com/local/writereview?placeid=ChIJuTfwafODKGURv8sw6Pg4T1c&source=g.page.m.kd._&laa=lu-desktop-review-solicitation&pli=1"


def review_url():
    """Power House's Google review link (Payments → Settings; the Reviews page uses the same one)."""
    row = db.session.get(CompanySetting, "google_review_url")
    return row.value.strip() if row and row.value.strip() else DEFAULT_REVIEW_URL


def reminder_text(invoice):
    job, ag = invoice.job, invoice.agreement
    who = job.client.first_name or job.client.full_name
    late = invoice.days_due >= past_due_days()
    return (f"Hi {who},\n\n{'This is a reminder that' if not late else 'Our records show that'} invoice {invoice.number} for \"{job.title}\" "
            f"(${invoice.amount:,.2f}, {invoice.label}) {'is due' if not late else 'is now past due'}. You can see it and pay by check or "
            f"credit card here:\n\n{agreement_link(ag)}\n\nIf you've already sent it, thank you, and please ignore this note. Questions? "
            f"Just reply or call us.\n\nThank you,\n{BUSINESS_NAME}")


def text_message(invoice):
    job = invoice.job
    return (f"Hi {job.client.first_name or job.client.full_name}, this is {BUSINESS_NAME}. A reminder that invoice {invoice.number} "
            f"(${invoice.amount:,.2f}) for {job.title} is due. You can pay here: {agreement_link(invoice.agreement)} Thank you!")


def review_text(job):
    link = review_url()
    return (f"Hi {job.client.first_name or job.client.full_name},\n\nThank you for choosing {BUSINESS_NAME} for \"{job.title}\". If you were "
            f"happy with our work, would you take a minute to leave us a Google review? It helps a small local business more than you know."
            f"\n\n{link}\n\nThank you,\n{BUSINESS_NAME}")


def sms_link(phone, body):
    digits = re.sub(r"[^\d+]", "", phone or "")
    return f"sms:{digits}?&body={url_quote(body, safe='')}" if digits else ""


def log_follow_up(job, kind, note="", invoice=None):
    db.session.add(PaymentFollowUp(job_id=job.id, invoice_id=invoice.id if invoice else None, kind=kind, note=note[:500],
                                   user_id=current_user.id if current_user.is_authenticated else None))


def payments_board():
    """What needs doing to get paid: past due, due, awaiting the next payment, and recent finished jobs to ask for a review."""
    open_invoices = (JobInvoice.query.join(Job, JobInvoice.job_id == Job.id)
                     .options(db.contains_eager(JobInvoice.job).joinedload(Job.client).lazyload(Client.jobs))
                     .filter(JobInvoice.status.in_(["due", "pending"]), Job.archived_at.is_(None)).all())
    paid_jobs = {job_id for (job_id,) in db.session.query(JobInvoice.job_id).filter(JobInvoice.status == "paid").distinct()}
    limit = past_due_days()
    past_due, due, second = [], [], {}
    for inv in open_invoices:
        if inv.agreement is None or not inv.agreement.is_approved:
            continue
        if inv.status == "due":
            (past_due if inv.days_due >= limit else due).append(inv)
        elif inv.job_id in paid_jobs:
            second.setdefault(inv.job_id, inv)            # the first unpaid one after a payment: the "second payment"
    for inv in open_invoices:                            # a due one after a payment is a second payment too
        if inv.status == "due" and inv.job_id in paid_jobs:
            second[inv.job_id] = inv
    past_due.sort(key=lambda i: -i.days_due)
    due.sort(key=lambda i: -i.days_due)
    since = datetime.utcnow() - timedelta(days=REVIEW_DAYS)
    asked = {job_id for (job_id,) in db.session.query(PaymentFollowUp.job_id).filter(PaymentFollowUp.kind == "review").distinct()}
    finished = (Job.query.options(db.joinedload(Job.client).lazyload(Client.jobs), db.defer(Job.jobber_raw), db.lazyload(Job.schedule_visits),
                                  db.lazyload(Job.visits), db.lazyload(Job.expenses))
                .filter(Job.status == "completed", Job.archived_at.is_(None), Job.updated_at >= since).order_by(Job.updated_at.desc()).limit(60).all())
    reviews = [j for j in finished if j.id not in asked]
    ids = {i.id for i in past_due + due + list(second.values())}
    history = {}
    for row in PaymentFollowUp.query.filter(PaymentFollowUp.invoice_id.in_(ids or [0])).order_by(PaymentFollowUp.created_at.desc()):
        history.setdefault(row.invoice_id, []).append(row)
    return {"past_due": past_due, "due": due, "second": sorted(second.values(), key=lambda i: (i.status != "due", i.job_id)),
            "reviews": reviews, "history": history, "limit": limit}


@app.route("/payments")
@login_required
def payments():
    board = payments_board()
    return render_template("payments.html", board=board, plans=plans_board(), plan_charge_text=plan_charge_text, kinds=FOLLOW_KINDS, reminder_text=reminder_text, text_message=text_message,
                           review_text=review_text, sms_link=sms_link, review_link=review_url(), gmail_on=gmail_ready())


@app.route("/payments/settings", methods=["POST"])
@login_required
def payments_settings():
    check_csrf()
    days = request.form.get("past_due_days", type=int)
    if days is None or not 1 <= days <= 120:
        flash("Past due after: a number of days from 1 to 120.", "error")
        return redirect(url_for("payments"))
    row = db.session.get(CompanySetting, "past_due_days") or CompanySetting(key="past_due_days")
    row.value = str(days)
    db.session.add(row)
    url = request.form.get("review_url", "").strip()[:500]
    if url and not url.startswith("https://"):
        flash("The Google review link must start with https://", "error")
        return redirect(url_for("payments"))
    if "review_url" in request.form:
        link = db.session.get(CompanySetting, "google_review_url") or CompanySetting(key="google_review_url")
        link.value = url
        db.session.add(link)
    db.session.commit()
    flash("Saved.", "success")
    return redirect(url_for("payments"))


@app.route("/payments/residential-plans", methods=["POST"])
@login_required
def residential_plans_save():
    """1.90.0: the residential yearly plans (a name, a yearly price, visits a year, what's included), offered on residential jobs."""
    check_csrf()
    rows = []
    names, amounts, visits, whats = (request.form.getlist(k + "[]") for k in ("plan_level", "plan_amount", "plan_visits", "plan_what"))
    for i, name in enumerate(names[:RESIDENTIAL_PLANS_MAX]):
        name = " ".join(name.split())[:60]
        if not name:
            continue
        try:
            amount = round(float(str(amounts[i]).replace("$", "").replace(",", "")), 2)
            count = int(visits[i])
        except (IndexError, ValueError):
            amount, count = 0, 0
        if amount <= 0 or count not in (1, 2, 3, 4, 6, 12) or name.casefold() == "custom" or any(r["level"].casefold() == name.casefold() for r in rows):
            flash(f"{name}: give it a yearly price above $0, the visits a year, and a name no other plan has.", "error")
            return redirect(url_for("payments") + "#residential-plans")
        rows.append({"level": name, "amount": amount, "visits": count, "what": " ".join((whats[i] if i < len(whats) else "").split())[:500]})
    row = db.session.get(CompanySetting, "residential_plans") or CompanySetting(key="residential_plans")
    row.value = json.dumps(rows)
    db.session.add(row)
    db.session.commit()
    flash(f"Saved {len(rows)} residential plan{'s' if len(rows) != 1 else ''}.", "success")
    return redirect(url_for("payments"))


def _open_invoice(invoice_id):
    invoice = db.get_or_404(JobInvoice, invoice_id)
    if invoice.status not in ("due", "pending") or invoice.agreement is None or not invoice.agreement.is_approved:
        abort(404)
    return invoice


@app.route("/payments/<int:invoice_id>/remind", methods=["POST"])
@login_required
def payment_reminder(invoice_id):
    """Email the reminder the person read (and maybe changed), now: the only way a reminder is emailed."""
    check_csrf()
    invoice = _open_invoice(invoice_id)
    if invoice.status != "due":
        flash("That invoice isn't due yet: send it from the job first.", "error")
        return redirect(url_for("payments"))
    body = request.form.get("body", "").strip()[:5000] or reminder_text(invoice)
    sent, why = send_client_email(invoice.job.client.email, f"Reminder: invoice {invoice.number} — {invoice.job.title}", body)
    if sent:
        log_follow_up(invoice.job, "email", f"To {invoice.job.client.email}", invoice)
    db.session.commit()
    flash(f"Reminder emailed to {invoice.job.client.email}." if sent else f"Not emailed: {why}", "success" if sent else "error")
    return redirect(url_for("payments") + f"#inv-{invoice.id}")


@app.route("/payments/<int:invoice_id>/log", methods=["POST"])
@login_required
def payment_log(invoice_id):
    """The person texted, called or mailed a letter: it goes in the invoice's history."""
    check_csrf()
    invoice = _open_invoice(invoice_id)
    kind = request.form.get("kind", "")
    if kind not in ("text", "call", "letter"):
        abort(400)
    log_follow_up(invoice.job, kind, request.form.get("note", "").strip(), invoice)
    db.session.commit()
    flash(f"{FOLLOW_KINDS[kind]}: noted on invoice {invoice.number}.", "success")
    return redirect(url_for("payments") + f"#inv-{invoice.id}")


@app.route("/payments/<int:invoice_id>/letter")
@login_required
def payment_letter(invoice_id):
    """A past-due letter to print and mail by hand."""
    invoice = _open_invoice(invoice_id)
    return render_template("payment_letter.html", invoice=invoice, job=invoice.job, client=invoice.job.client, today=pa_today(),
                           business=BUSINESS_NAME, address=get_dispatch_address(), link=agreement_link(invoice.agreement), checks=check_instructions())


@app.route("/payments/review/<int:job_id>", methods=["POST"])
@login_required
def review_request(job_id):
    """Ask for a Google review: emailed when the person presses Send, or noted as texted / asked in person."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    how = request.form.get("how", "email")
    if how == "email":
        body = request.form.get("body", "").strip()[:5000] or review_text(job)
        sent, why = send_client_email(job.client.email if job.client else "", f"Thank you from {BUSINESS_NAME}", body)
        if not sent:
            flash(f"Not emailed: {why}", "error")
            return redirect(url_for("payments") + "#reviews")
        log_follow_up(job, "review", f"Emailed {job.client.email}")
    elif how in ("text", "person", "skip"):
        log_follow_up(job, "review", {"text": "Texted", "person": "Asked in person", "skip": "Not asking"}[how])
    else:
        abort(400)
    db.session.commit()
    flash("Review request noted." if how != "email" else f"Review request emailed to {job.client.email}.", "success")
    return redirect(url_for("payments") + "#reviews")


# ---------------- Yearly generator maintenance plans (1.71.0) ----------------
# A plan on a job (Bronze · Silver · Gold · Platinum from MAINTENANCE_PLANS, or Custom) bills once a year. Nothing bills or sends by
# itself: when a year comes up (PLAN_BILL_AHEAD days before) the plan shows on Payments with "Make this year's charge"; the office
# makes it, then presses Send (an email with how to pay) and marks it paid. The plan's visits are listed on the job.

PLAN_BILL_AHEAD = 30
PLAN_VISITS = {"Bronze": 1, "Silver": 2, "Gold": 2, "Platinum": 4}


RESIDENTIAL_PLANS_MAX = 6


def residential_plans():
    """1.90.0: the residential yearly plans the office set up (Payments → Yearly plans): [{"level", "amount", "visits", "what"}]."""
    row = db.session.get(CompanySetting, "residential_plans")
    try:
        value = json.loads(row.value) if row and row.value else []
    except ValueError:
        value = []
    found = []
    for item in value if isinstance(value, list) else []:
        try:
            found.append({"level": str(item["level"])[:60], "amount": round(float(item["amount"]), 2), "visits": int(item["visits"]), "what": str(item.get("what") or "")[:500]})
        except (KeyError, TypeError, ValueError):
            continue
    return found


app.jinja_env.globals.update(residential_plans=residential_plans, RESIDENTIAL_PLANS_MAX=RESIDENTIAL_PLANS_MAX)


def plan_levels(kind=""):
    """The yearly plans a job is offered: a residential job the residential ones, a commercial job the commercial (SASD) ones, a job not
    marked either both (commercial first, as before 1.90.0)."""
    commercial = [{"level": level, "amount": price, "what": what, "visits": PLAN_VISITS[level], "market": "commercial"} for level, price, what in MAINTENANCE_PLANS]
    residential = [dict(row, market="residential") for row in residential_plans()]
    if kind == "residential":
        return residential
    if kind == "commercial":
        return commercial
    return commercial + [row for row in residential if row["level"] not in {c["level"] for c in commercial}]


def make_plan_charge(plan):
    """This plan's next year as a charge (due, not sent). Returns it, or None when that year already has one."""
    start = plan.next_due
    if any(c.period_start == start and c.status != "void" for c in plan.charges):
        return None
    charge = PlanCharge(plan=plan, job_id=plan.job_id, period_start=start, period_end=add_months(start, 12) - timedelta(days=1),
                        amount=round(plan.amount, 2), status="due", number=f"{plan.job.job_number or plan.job_id}-P{len(plan.charges) + 1}")
    db.session.add(charge)
    plan.next_due = add_months(start, 12)
    return charge


def plan_charge_text(charge):
    job, plan = charge.job, charge.plan
    return (f"Hi {job.client.first_name or job.client.full_name},\n\nThank you for keeping your generator on our {plan.name}. Here is the "
            f"charge for {charge.period_start.strftime('%B %-d, %Y')} to {charge.period_end.strftime('%B %-d, %Y')}: ${charge.amount:,.2f} "
            f"(number {charge.number}).\n\n{check_instructions()}\n\nTo pay by credit card, just call or reply and we'll take care of it.\n\n"
            f"Thank you,\n{BUSINESS_NAME}")


def plans_board():
    """Plans whose next year is coming up (ready to bill) and plan charges not paid yet."""
    soon = pa_today() + timedelta(days=PLAN_BILL_AHEAD)
    ready = (MaintenancePlan.query.options(db.joinedload(MaintenancePlan.job).joinedload(Job.client).lazyload(Client.jobs))
             .filter(MaintenancePlan.active.is_(True), MaintenancePlan.next_due <= soon).order_by(MaintenancePlan.next_due).all())
    unpaid = (PlanCharge.query.options(db.joinedload(PlanCharge.job).joinedload(Job.client).lazyload(Client.jobs), db.joinedload(PlanCharge.plan))
              .filter(PlanCharge.status == "due").order_by(PlanCharge.due_at).all())
    return {"ready": ready, "unpaid": unpaid}


@app.route("/jobs/<int:job_id>/plan", methods=["POST"])
@login_required
def save_plan(job_id):
    """Start a yearly plan on the job, or change the one it has."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    levels = {row["level"]: row for row in plan_levels(job.kind)}
    level = request.form.get("level", "")
    back = url_for("job_detail", job_id=job.id) + "#plan"
    try:
        amount = round(float(request.form.get("amount", "") or levels.get(level, {}).get("amount", 0)), 2)
        started = date.fromisoformat(request.form.get("started_on", "") or pa_today().isoformat())
        visits = int(request.form.get("visits", "") or levels.get(level, {}).get("visits", 1))
    except ValueError:
        flash("Check the amount, the start day and the visits a year.", "error")
        return redirect(back)
    if level not in levels and level != "Custom" or amount <= 0 or visits not in (1, 2, 3, 4, 6, 12):
        flash("Pick a plan, a yearly amount above $0 and the visits a year.", "error")
        return redirect(back)
    plan = next((p for p in job.plans if p.active), None)
    name = f"{level} generator maintenance plan" if level != "Custom" else (request.form.get("name", "").strip()[:160] or "Generator maintenance plan")
    if plan is None:
        plan = MaintenancePlan(job=job, started_on=started, next_due=started, created_by_user_id=current_user.id)
        db.session.add(plan)
        made = True
    else:
        made = False
    plan.level, plan.name, plan.amount, plan.visits_per_year = level, name, amount, visits
    plan.notes = request.form.get("notes", "").strip()[:500]
    if not made and started != plan.started_on and not plan.charges:
        plan.started_on = plan.next_due = started
    db.session.flush()
    said = [f"{'Started' if made else 'Saved'} the {name}: ${amount:,.2f} a year, {visits} visit{'s' if visits != 1 else ''}."]
    if request.form.get("bill_now") == "1":
        charge = make_plan_charge(plan)
        if charge:
            said.append(f"Charge {charge.number} for ${charge.amount:,.2f} is ready: nothing was emailed. Send it from Payments or below.")
    db.session.commit()
    flash(" ".join(said), "success")
    return redirect(back)


@app.route("/plans/<int:plan_id>/stop", methods=["POST"])
@login_required
def stop_plan(plan_id):
    check_csrf()
    plan = db.get_or_404(MaintenancePlan, plan_id)
    plan.active, plan.stopped_at = False, datetime.utcnow()
    db.session.commit()
    flash(f"Stopped the {plan.name}. It stays on the job with its charges.", "success")
    return redirect(url_for("job_detail", job_id=plan.job_id) + "#plan")


@app.route("/plans/<int:plan_id>/charge", methods=["POST"])
@login_required
def plan_charge_make(plan_id):
    """The office makes the next year's charge (never made by itself)."""
    check_csrf()
    plan = db.get_or_404(MaintenancePlan, plan_id)
    if not plan.active:
        abort(404)
    charge = make_plan_charge(plan) if plan.next_due <= pa_today() + timedelta(days=PLAN_BILL_AHEAD) else None
    db.session.commit()
    flash(f"Charge {charge.number} (${charge.amount:,.2f}) is ready. Nothing was emailed: press Send when you're ready." if charge
          else f"The year starting {plan.next_due.strftime('%b %-d, %Y')} can be billed from {PLAN_BILL_AHEAD} days before it.", "success" if charge else "error")
    return redirect(request.form.get("back") or url_for("payments") + "#plans")


@app.route("/plan-charges/<int:charge_id>/send", methods=["POST"])
@login_required
def plan_charge_send(charge_id):
    check_csrf()
    charge = db.get_or_404(PlanCharge, charge_id)
    if charge.status != "due":
        abort(404)
    body = request.form.get("body", "").strip()[:5000] or plan_charge_text(charge)
    to = charge.job.client.email if charge.job.client else ""
    sent, why = send_client_email(to, f"{charge.plan.name} — {charge.number}", body)
    if sent:
        charge.sent_at, charge.sent_to = datetime.utcnow(), to
        log_follow_up(charge.job, "email", f"Plan charge {charge.number} to {to}")
    db.session.commit()
    flash(f"Emailed {charge.number} to {to}." if sent else f"Not emailed: {why}", "success" if sent else "error")
    return redirect(request.form.get("back") or url_for("payments") + "#plans")


@app.route("/plan-charges/<int:charge_id>/paid", methods=["POST"])
@login_required
def plan_charge_paid(charge_id):
    check_csrf()
    charge = db.get_or_404(PlanCharge, charge_id)
    method = request.form.get("method", "check")
    if charge.status != "due" or method not in ("check", "cash", "card", "other"):
        abort(400)
    charge.status, charge.paid_at, charge.paid_method = "paid", datetime.utcnow(), method
    charge.paid_note = f"Marked paid by {current_user.username}"
    db.session.commit()
    flash(f"{charge.number} is paid ({method}).", "success")
    return redirect(request.form.get("back") or url_for("payments") + "#plans")


@app.route("/time-tracking/collected", methods=["POST"])
@login_required
def collected_on_site():
    """The technician ticks that they collected the client's payment on site (check, cash or card)."""
    check_csrf()
    invoice = db.get_or_404(JobInvoice, request.form.get("invoice_id", type=int) or 0)
    method = request.form.get("method", "")
    back = url_for("time_tracking")
    if request.form.get("collected") != "1" or method not in ("check", "cash", "card"):
        flash("Tick that you collected it and how they paid.", "error")
        return redirect(back)
    if invoice.status not in ("due", "pending") or invoice.agreement is None or not invoice.agreement.is_approved:
        flash("That invoice isn't open.", "error")
        return redirect(back)
    mark_invoice_paid(invoice, method, f"Collected on site by {current_user.username}")
    log_follow_up(invoice.job, "onsite", f"{method.title()}, by {current_user.username}", invoice)
    db.session.commit()
    flash(f"Payment noted: invoice {invoice.number}, ${invoice.amount:,.2f} by {method}. The office will see it.", "success")
    return redirect(back)


def next_invoice(job):
    """The invoice a technician would collect on site: the due one first, else the next one waiting."""
    open_ones = [i for i in job.invoices if i.status in ("due", "pending") and i.agreement is not None and i.agreement.is_approved]
    open_ones.sort(key=lambda i: (i.status != "due", i.position))
    return open_ones[0] if open_ones else None


app.jinja_env.globals["next_invoice"] = next_invoice


@app.route("/jobs/<int:job_id>/invoices/<int:invoice_id>/paid", methods=["POST"])
@login_required
def record_invoice_paid(job_id, invoice_id):
    """The office records a payment (a check, cash, the financing)."""
    check_csrf()
    invoice = db.get_or_404(JobInvoice, invoice_id)
    method = request.form.get("method", "check")
    if invoice.job_id != job_id or invoice.status == "void" or method not in ("check", "cash", "card", "financing", "other"):
        flash("That payment could not be recorded.", "error")
        return redirect(url_for("job_detail", job_id=job_id) + "#terms")
    mark_invoice_paid(invoice, method, request.form.get("note", "").strip())
    db.session.commit()
    flash(f"Invoice {invoice.number} is paid ({method}).", "success")
    return redirect(url_for("job_detail", job_id=job_id) + "#terms")


def _agreement_or_404(token):
    ag = JobAgreement.query.filter_by(token=token).first()
    if ag is None or ag.job is None:
        abort(404)
    return ag


@app.route("/c/<token>")
def client_agreement(token):
    """The client's link (no sign-in): the option they chose, the extra line items, the terms, Approve (when their consent is
    needed) and their invoice with Pay by check / credit card."""
    ag = _agreement_or_404(token)
    current = next((i for i in ag.live_invoices if i.status == "due"), None)
    return render_template("client_agreement.html", ag=ag, job=ag.job, option=ag.quote_option, current=current,
                           stripe_on=stripe_ready(), check_words=check_instructions(), said=request.args.get("said", "")[:300],
                           business=BUSINESS_NAME, schedule=billing.schedule(ag.terms_key, ag.total, ag.milestone))


@app.route("/c/<token>/approve", methods=["POST"])
def client_approve(token):
    check_csrf()
    ag = _agreement_or_404(token)
    name = request.form.get("name", "").strip()[:160]
    if ag.is_approved:
        return redirect(url_for("client_agreement", token=token))
    if not name or request.form.get("agree") != "1":
        return redirect(url_for("client_agreement", token=token, said="Type your name and tick the box to approve."))
    ag.approved_at = datetime.utcnow()
    ag.approved_name = name
    ag.approved_ip = (request.headers.get("X-Forwarded-For") or request.remote_addr or "").split(",")[0].strip()[:64]
    if ag.job.status not in {"approved", "scheduled", "active", "completed"}:
        ag.job.status = "approved"
    make_invoices(ag)
    db.session.commit()
    return redirect(url_for("client_agreement", token=token, said="Thank you! Your quote is approved.") + "#pay")


def _client_invoice(ag, invoice_id):
    invoice = db.session.get(JobInvoice, invoice_id)
    if invoice is None or invoice.agreement_id != ag.id or invoice.status != "due" or not ag.is_approved:
        abort(404)
    return invoice


@app.route("/c/<token>/invoices/<int:invoice_id>/check", methods=["POST"])
def client_pay_check(token, invoice_id):
    check_csrf()
    ag = _agreement_or_404(token)
    invoice = _client_invoice(ag, invoice_id)
    invoice.check_promised_at = invoice.check_promised_at or datetime.utcnow()
    db.session.commit()
    return redirect(url_for("client_agreement", token=token, said="Thank you. " + check_instructions()) + "#pay")


@app.route("/c/<token>/invoices/<int:invoice_id>/card", methods=["POST"])
def client_pay_card(token, invoice_id):
    check_csrf()
    ag = _agreement_or_404(token)
    invoice = _client_invoice(ag, invoice_id)
    if not stripe_ready() or invoice.is_financing:
        return redirect(url_for("client_agreement", token=token, said="Card payments are not set up yet: please pay by check.") + "#pay")
    try:
        found = billing.stripe_checkout(
            billing_secret("stripe_secret"), invoice.amount, f"Invoice {invoice.number} — {ag.job.title}", invoice.label,
            public_url("client_card_done", token=token, invoice_id=invoice.id) + "?session_id={CHECKOUT_SESSION_ID}",
            public_url("client_agreement", token=token) + "#pay", invoice.id, ag.job.client.email)
    except billing.BillingError as exc:
        app.logger.warning("Stripe checkout failed: %s", exc)
        return redirect(url_for("client_agreement", token=token, said="The card payment page could not open. Please try again, or pay by check.") + "#pay")
    invoice.stripe_session_id = found["id"]
    db.session.commit()
    return redirect(found["url"])


@app.route("/c/<token>/invoices/<int:invoice_id>/card-done")
def client_card_done(token, invoice_id):
    """Back from Stripe: Stripe is asked whether it was really paid (never trusts the address alone)."""
    ag = _agreement_or_404(token)
    invoice = db.session.get(JobInvoice, invoice_id)
    if invoice is None or invoice.agreement_id != ag.id:
        abort(404)
    session_id = request.args.get("session_id", "")
    if invoice.status != "paid" and session_id and session_id == invoice.stripe_session_id and stripe_ready():
        try:
            found = billing.stripe_session(billing_secret("stripe_secret"), session_id)
            if found.get("payment_status") == "paid" and str((found.get("metadata") or {}).get("invoice_id")) == str(invoice.id):
                mark_invoice_paid(invoice, "card", "Stripe " + session_id)
                db.session.commit()
        except billing.BillingError as exc:
            app.logger.warning("Stripe session check failed: %s", exc)
    said = "Thank you! Your payment is in." if invoice.status == "paid" else "We have not seen the payment yet; it shows here once Stripe confirms it."
    return redirect(url_for("client_agreement", token=token, said=said) + "#pay")


@app.route("/stripe/webhook", methods=["POST"])
def stripe_webhook():
    """Stripe tells us a card payment finished (checkout.session.completed). Signed with the webhook secret."""
    payload = request.get_data()
    if not billing.stripe_signed(payload, request.headers.get("Stripe-Signature", ""), billing_secret("stripe_webhook")):
        return jsonify({"ok": False}), 400
    try:
        event = json.loads(payload)
    except ValueError:
        return jsonify({"ok": False}), 400
    obj = (event.get("data") or {}).get("object") or {}
    if event.get("type") in ("checkout.session.completed", "checkout.session.async_payment_succeeded") and obj.get("payment_status") == "paid":
        invoice = db.session.get(JobInvoice, int((obj.get("metadata") or {}).get("invoice_id") or 0))
        if invoice is not None and invoice.stripe_session_id == obj.get("id"):
            mark_invoice_paid(invoice, "card", "Stripe " + obj.get("id", ""))
            db.session.commit()
    return jsonify({"ok": True})


# Settings -> Invoices & payments
def google_callback_url():
    return url_for("billing_google_callback", _external=True, _scheme="https")


@app.route("/settings/billing/google", methods=["POST"])
@login_required
def billing_google_keys():
    check_csrf()
    client_id = "".join(request.form.get("client_id", "").split())
    secret = "".join(request.form.get("client_secret", "").split())
    if not client_id or not (secret or billing_secret("google_client_secret")):
        flash("Paste the Client ID and Client secret from your Google Cloud console (APIs & Services → Credentials).", "error")
        return redirect(url_for("settings") + "#billing")
    if client_id != billing_setting("google_client_id"):
        put_billing_secret("google_tokens", "", commit=False); put_billing_setting("gmail_address", "", commit=False)
    put_billing_setting("google_client_id", client_id, commit=False)
    if secret:
        put_billing_secret("google_client_secret", secret, commit=False)
    db.session.commit()
    session["google_state"] = secrets.token_urlsafe(24)
    return redirect(billing.google_authorize_url(client_id, google_callback_url(), session["google_state"]))


@app.route("/settings/billing/google/callback")
@login_required
def billing_google_callback():
    expected = session.pop("google_state", "")
    if request.args.get("error"):
        flash("Gmail did not connect: " + request.args.get("error", ""), "error")
    elif not expected or not secrets.compare_digest(expected, request.args.get("state", "")):
        flash("That sign-in link was stale. Press Connect Gmail again.", "error")
    else:
        try:
            tokens = billing.google_exchange(billing_setting("google_client_id"), billing_secret("google_client_secret"),
                                             request.args.get("code", ""), google_callback_url())
            address = billing.gmail_address(tokens["access_token"])
            put_billing_secret("google_tokens", json.dumps(tokens), commit=False)
            put_billing_setting("gmail_address", address, commit=False)
            db.session.commit()
            flash(f"Gmail is connected: invoices go out from {address}.", "success")
        except billing.BillingError as exc:
            flash(str(exc), "error")
    return redirect(url_for("settings") + "#billing")


@app.route("/settings/billing/google/disconnect", methods=["POST"])
@login_required
def billing_google_disconnect():
    check_csrf()
    put_billing_secret("google_tokens", "", commit=False); put_billing_setting("gmail_address", "", commit=False)
    db.session.commit()
    flash("Gmail is disconnected. Invoices are no longer emailed until it is connected again.", "success")
    return redirect(url_for("settings") + "#billing")


@app.route("/settings/billing/test-email", methods=["POST"])
@login_required
def billing_test_email():
    check_csrf()
    to = request.form.get("to", "").strip()
    sent, why = send_client_email(to, f"Test email from {BUSINESS_NAME}", "This is a test: invoices will go out from this mailbox.")
    db.session.commit()
    flash(f"Test email sent to {to}." if sent else why, "success" if sent else "error")
    return redirect(url_for("settings") + "#billing")


@app.route("/settings/billing/stripe", methods=["POST"])
@login_required
def billing_stripe_keys():
    check_csrf()
    key = "".join(request.form.get("secret_key", "").split())
    hook = "".join(request.form.get("webhook_secret", "").split())
    if key:
        if not key.startswith(("sk_", "rk_")):
            flash("That is not a Stripe secret key (it starts with sk_live_ or sk_test_).", "error")
            return redirect(url_for("settings") + "#billing")
        try:
            name = billing.stripe_check(key)
        except billing.BillingError as exc:
            flash(str(exc), "error")
            return redirect(url_for("settings") + "#billing")
        put_billing_secret("stripe_secret", key, commit=False)
        put_billing_setting("stripe_account", name or "Stripe account", commit=False)
        put_billing_setting("stripe_mode", "test" if "_test_" in key else "live", commit=False)
    if hook:
        put_billing_secret("stripe_webhook", hook, commit=False)
    db.session.commit()
    flash("Stripe is set up: clients can pay invoices by credit card." if stripe_ready() else "Saved.", "success")
    return redirect(url_for("settings") + "#billing")


@app.route("/settings/billing/stripe/remove", methods=["POST"])
@login_required
def billing_stripe_remove():
    check_csrf()
    put_billing_secret("stripe_secret", "", commit=False); put_billing_secret("stripe_webhook", "", commit=False)
    put_billing_setting("stripe_account", "", commit=False)
    db.session.commit()
    flash("Stripe is removed: clients can no longer pay by card.", "success")
    return redirect(url_for("settings") + "#billing")


@app.route("/settings/billing/details", methods=["POST"])
@login_required
def billing_details():
    check_csrf()
    put_billing_setting("check_instructions", request.form.get("check_instructions", "").strip()[:600], commit=False)
    db.session.commit()
    flash("Saved how clients pay by check.", "success")
    return redirect(url_for("settings") + "#billing")


def billing_settings_view():
    return {"google_client_id": billing_setting("google_client_id"), "gmail_address": billing_setting("gmail_address"),
            "gmail_ready": gmail_ready(), "callback": google_callback_url(), "stripe_ready": stripe_ready(),
            "stripe_account": billing_setting("stripe_account"), "stripe_mode": billing_setting("stripe_mode"),
            "stripe_hook": bool(billing_secret("stripe_webhook")), "webhook_url": url_for("stripe_webhook", _external=True, _scheme="https"),
            "check_instructions": billing_setting("check_instructions"), "check_default": check_instructions()}



# ---------------- QuickBooks, read only (1.73.0) ----------------
# Settings → QuickBooks: connect once (Intuit's OAuth, the accounting scope), then "Read QuickBooks now" (a person's press) reads the
# customers, invoices and payments into instance/quickbooks and the page compares them with Power House's invoices and plan charges.
# Nothing is written to QuickBooks: quickbooks.py has no write.

QB_DIR = os.path.join(basedir, "instance", "quickbooks")
QB_KEEP = 5


def qb_ready():
    return bool(billing_setting("qb_client_id") and billing_secret("qb_tokens") and billing_setting("qb_realm"))


def qb_callback_url():
    return url_for("quickbooks_callback", _external=True, _scheme="https")


def qb_last_read():
    try:
        state = json.loads(billing_setting("qb_read") or "{}")
    except ValueError:
        return {}, None
    path = state.get("file") or ""
    if not path or not os.path.isfile(path):
        return state, None
    try:
        with open(path, encoding="utf-8") as handle:
            return state, json.load(handle)
    except (OSError, ValueError):
        return state, None


def qb_ours():
    """Power House's invoices and plan charges that are due or paid, as plain dicts for quickbooks.match."""
    rows = []
    for inv in (JobInvoice.query.options(db.joinedload(JobInvoice.job).joinedload(Job.client).lazyload(Client.jobs))
                .filter(JobInvoice.status.in_(("due", "paid"))).all()):
        person = inv.job.client
        rows.append({"key": "inv-%d" % inv.id, "number": inv.number or "", "name": person.full_name if person else "",
                     "email": ((person.email if person else "") or "").strip().lower(), "amount": round(inv.amount or 0, 2),
                     "paid": inv.status == "paid", "job": inv.job, "label": inv.label or "Invoice"})
    for charge in (PlanCharge.query.options(db.joinedload(PlanCharge.job).joinedload(Job.client).lazyload(Client.jobs))
                   .filter(PlanCharge.status.in_(("due", "paid"))).all()):
        person = charge.job.client
        rows.append({"key": "plan-%d" % charge.id, "number": charge.number or "", "name": person.full_name if person else "",
                     "email": ((person.email if person else "") or "").strip().lower(), "amount": round(charge.amount or 0, 2),
                     "paid": charge.status == "paid", "job": charge.job, "label": "Maintenance plan"})
    return rows


def qb_compare(data):
    """Where Power House and QuickBooks disagree, from the last read."""
    if not data:
        return None
    pairs, ours_alone, theirs_alone = qbo.match(qb_ours(), qbo.invoices(data))
    return {"paid_here": [(o, t) for o, t in pairs if o["paid"] and t["balance"] > 0.005],
            "paid_there": [(o, t) for o, t in pairs if not o["paid"] and t["balance"] <= 0.005],
            "agree": sum(1 for o, t in pairs if o["paid"] == (t["balance"] <= 0.005)),
            "missing": ours_alone, "theirs_open": [t for t in theirs_alone if t["balance"] > 0.005],
            "payments": len(data.get("Payment") or []), "customers": len(data.get("Customer") or [])}


@app.route("/settings/quickbooks")
@login_required
def quickbooks_page():
    state, data = qb_last_read()
    return render_template("quickbooks.html", ready=qb_ready(), client_id=billing_setting("qb_client_id"),
                           has_secret=bool(billing_secret("qb_client_secret")), mode=billing_setting("qb_mode") or "production",
                           company=billing_setting("qb_company"), callback=qb_callback_url(), state=state, compare=qb_compare(data))


@app.route("/settings/quickbooks/keys", methods=["POST"])
@login_required
def quickbooks_keys():
    check_csrf()
    client_id = "".join(request.form.get("client_id", "").split())
    secret = "".join(request.form.get("client_secret", "").split())
    mode = "sandbox" if request.form.get("mode") == "sandbox" else "production"
    if not client_id or not (secret or billing_secret("qb_client_secret")):
        flash("Paste the Client ID and Client Secret from your Intuit developer app (Keys & credentials).", "error")
        return redirect(url_for("quickbooks_page"))
    if client_id != billing_setting("qb_client_id") or mode != (billing_setting("qb_mode") or "production"):
        put_billing_secret("qb_tokens", "", commit=False); put_billing_setting("qb_realm", "", commit=False)
        put_billing_setting("qb_company", "", commit=False)
    put_billing_setting("qb_client_id", client_id, commit=False); put_billing_setting("qb_mode", mode, commit=False)
    if secret:
        put_billing_secret("qb_client_secret", secret, commit=False)
    db.session.commit()
    session["qb_state"] = secrets.token_urlsafe(24)
    return redirect(qbo.authorize_url(client_id, qb_callback_url(), session["qb_state"]))


@app.route("/settings/quickbooks/callback")
@login_required
def quickbooks_callback():
    expected = session.pop("qb_state", "")
    if request.args.get("error"):
        flash("QuickBooks did not connect: " + request.args.get("error", ""), "error")
    elif not expected or not secrets.compare_digest(expected, request.args.get("state", "")):
        flash("That sign-in link was stale. Press Connect QuickBooks again.", "error")
    elif not request.args.get("realmId"):
        flash("QuickBooks did not say which company was picked. Connect again and pick the company.", "error")
    else:
        client_id, secret, realm = billing_setting("qb_client_id"), billing_secret("qb_client_secret"), request.args["realmId"][:40]
        mode = billing_setting("qb_mode") or "production"
        db.session.commit()
        try:
            tokens = qbo.exchange(client_id, secret, request.args.get("code", ""), qb_callback_url())
            company = qbo.company_name(tokens["access_token"], realm, mode)
            put_billing_secret("qb_tokens", json.dumps(tokens), commit=False)
            put_billing_setting("qb_realm", realm, commit=False); put_billing_setting("qb_company", company, commit=False)
            db.session.commit()
            flash("QuickBooks is connected%s. It is only read: nothing is written to QuickBooks." % (" to " + company if company else ""), "success")
        except qbo.QuickBooksError as exc:
            flash(str(exc), "error")
    return redirect(url_for("quickbooks_page"))


@app.route("/settings/quickbooks/disconnect", methods=["POST"])
@login_required
def quickbooks_disconnect():
    check_csrf()
    put_billing_secret("qb_tokens", "", commit=False); put_billing_setting("qb_realm", "", commit=False)
    put_billing_setting("qb_company", "", commit=False)
    db.session.commit()
    flash("QuickBooks is disconnected. The last read stays on this page.", "success")
    return redirect(url_for("quickbooks_page"))


@app.route("/settings/quickbooks/read", methods=["POST"])
@login_required
def quickbooks_read():
    """Read QuickBooks now (a person's press): customers, invoices and payments. Only reads."""
    check_csrf()
    if not qb_ready():
        flash("Connect QuickBooks first.", "error")
        return redirect(url_for("quickbooks_page"))
    client_id, secret, realm = billing_setting("qb_client_id"), billing_secret("qb_client_secret"), billing_setting("qb_realm")
    mode, by = billing_setting("qb_mode") or "production", current_user.username
    try:
        tokens = json.loads(billing_secret("qb_tokens") or "{}")
    except ValueError:
        tokens = {}
    db.session.commit()                                   # never hold the database while QuickBooks answers
    try:
        token, fresh = qbo.access(client_id, secret, tokens)
        if fresh != tokens:
            put_billing_secret("qb_tokens", json.dumps(fresh))
        data = qbo.read(token, realm, mode)
    except qbo.QuickBooksError as exc:
        flash(str(exc), "error")
        return redirect(url_for("quickbooks_page"))
    os.makedirs(QB_DIR, exist_ok=True)
    path = os.path.join(QB_DIR, "read-%s.json" % datetime.utcnow().strftime("%Y%m%d-%H%M%S-%f"))
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(data, handle)
    rel.prune(QB_DIR, "read-*.json", QB_KEEP)
    counts = {kind: len(data.get(kind) or []) for kind in qbo.KINDS}
    put_billing_setting("qb_read", {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": by, "file": path, "counts": counts})
    flash("Read QuickBooks: %d customers, %d invoices, %d payments. Nothing was changed in QuickBooks." % (
        counts["Customer"], counts["Invoice"], counts["Payment"]), "success")
    return redirect(url_for("quickbooks_page") + "#compare")


# ---------------- Sales ----------------

@app.route("/sales/onsite-checklist")
@login_required
def onsite_checklist():
    jobs = [job for job in Job.query.filter(~Job.status.in_(["completed", "declined"]), Job.archived_at.is_(None)).options(db.selectinload(Job.quotes), db.selectinload(Job.material_order)).order_by(Job.updated_at.desc()).all()
            if job.bucket == "in_works"]
    return render_template("onsite_checklist_select.html", jobs=jobs)


@app.route("/sales/onsite-checklist/<int:job_id>")
@login_required
def onsite_checklist_job(job_id):
    job = db.get_or_404(Job, job_id)
    inspection = OnsiteInspection.query.filter_by(job_id=job.id).order_by(OnsiteInspection.updated_at.desc()).first()
    return render_template("onsite_checklist.html", job=job, inspection=inspection, checklist=ONSITE_CHECKLIST, findings=inspection.findings if inspection else {}, top_sellers=TOP_SELLER_OPPORTUNITIES, api_ready=bool(os.environ.get("OPENAI_API_KEY")))


@app.route("/sales/onsite-checklist/<int:job_id>/save", methods=["POST"])
@login_required
def save_onsite_checklist(job_id):
    check_csrf()
    job = db.get_or_404(Job, job_id)
    inspection = OnsiteInspection.query.filter_by(job_id=job.id).order_by(OnsiteInspection.updated_at.desc()).first()
    if inspection is None:
        inspection = OnsiteInspection(job=job, created_by=current_user)
        db.session.add(inspection)
    allowed = {f"{category}::{position}": item for category, items in ONSITE_CHECKLIST for position, item in enumerate(items)}
    selected = set(request.form.getlist("finding")) & set(allowed)
    findings = {category: [item for position, item in enumerate(items) if f"{category}::{position}" in selected] for category, items in ONSITE_CHECKLIST}
    inspection.findings_json = json.dumps({key: values for key, values in findings.items() if values})
    inspection.observations = request.form.get("observations", "").strip()
    inspection.client_priorities = request.form.get("client_priorities", "").strip()
    home_age = request.form.get("home_age", "unknown")
    inspection.home_age = home_age if home_age in {"older", "newer", "unknown"} else "unknown"
    selected_top_sellers = [item for item in request.form.getlist("top_seller") if item in TOP_SELLER_OPPORTUNITIES]
    inspection.top_sellers_json = json.dumps(selected_top_sellers)
    upload_dir = os.path.join(app.static_folder, "uploads", "inspections")
    os.makedirs(upload_dir, exist_ok=True)
    for upload in request.files.getlist("photos"):
        if not upload or not upload.filename:
            continue
        extension = os.path.splitext(upload.filename)[1].lower()
        if extension not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif"}:
            flash(f'Skipped "{upload.filename}" because it is not a supported image.', "error")
            continue
        stored_name = f"{secrets.token_hex(10)}-{secure_filename(upload.filename)}"
        upload.save(os.path.join(upload_dir, stored_name))
        inspection.photos.append(OnsiteInspectionPhoto(original_name=upload.filename, stored_name=stored_name))
    inspection.updated_at = datetime.utcnow()
    if not inspection.ai_tip:
        inspection.ai_tip = generate_inspection_tip(job)
    db.session.commit()
    flash(f"Saved {inspection.checked_count} onsite finding(s) to job #{job.job_number}.", "success")
    return redirect(url_for("onsite_checklist_job", job_id=job.id))


@app.route("/sales/inspection-photos/<path:filename>")
@login_required
def inspection_photo(filename):
    return send_from_directory(os.path.join(app.static_folder, "uploads", "inspections"), secure_filename(filename))


@app.route("/sales/inspection-photos/<int:photo_id>/delete", methods=["POST"])
@login_required
def delete_inspection_photo(photo_id):
    check_csrf()
    photo = db.get_or_404(OnsiteInspectionPhoto, photo_id)
    job_id = photo.inspection.job_id
    db.session.delete(photo); db.session.commit()
    flash("Inspection photo removed.", "success")
    return redirect(url_for("onsite_checklist_job", job_id=job_id))


@app.route("/sales/onsite-checklist/<int:job_id>/tip", methods=["POST"])
@login_required
def refresh_inspection_tip(job_id):
    check_csrf()
    job = db.get_or_404(Job, job_id)
    inspection = OnsiteInspection.query.filter_by(job_id=job.id).order_by(OnsiteInspection.updated_at.desc()).first()
    if inspection is None:
        inspection = OnsiteInspection(job=job, created_by=current_user)
        db.session.add(inspection)
    inspection.ai_tip = generate_inspection_tip(job)
    db.session.commit()
    flash("Powerhouse tip refreshed from the job description.", "success")
    return redirect(url_for("onsite_checklist_job", job_id=job.id))


@app.route("/sales/reviews")
@login_required
def sales_reviews():
    return render_template("sales_reviews.html", review_url=review_url())


# ---------------- Clients, jobs, and schedule ----------------

@app.route("/clients")
@login_required
def clients():
    search = request.args.get("q", "").strip()
    query = Client.query
    if search:
        query = query.filter(db.or_(Client.first_name.ilike(f"%{search}%"), Client.last_name.ilike(f"%{search}%"), Client.email.ilike(f"%{search}%"), Client.phone.ilike(f"%{search}%"), Client.address_line1.ilike(f"%{search}%"), Client.company_name.ilike(f"%{search}%"), Client.tags.ilike(f"%{search}%")))
    sort = request.args.get("sort", "last")
    orders = {"last": (db.func.lower(Client.last_name), db.func.lower(Client.first_name)),
              "last_desc": (db.func.lower(Client.last_name).desc(), db.func.lower(Client.first_name).desc()),
              "first": (db.func.lower(Client.first_name), db.func.lower(Client.last_name)),
              "first_desc": (db.func.lower(Client.first_name).desc(), db.func.lower(Client.last_name).desc()),
              "newest": (Client.created_at.desc(),)}
    sort = sort if sort in orders else "last"
    return render_template("clients.html", clients=query.order_by(*orders[sort]).all(), search=search, sort=sort)


@app.route("/clients/new", methods=["GET", "POST"])
@login_required
def create_client():
    if request.method == "POST":
        check_csrf()
        client = Client()
        error = populate_client_from_form(client)
        if error:
            flash(error, "error")
            return render_template("client_form.html", client=None, form=request.form), 400
        db.session.add(client)
        db.session.commit()
        flash(f'Added client "{client.full_name}".', "success")
        next_page = request.args.get("next")
        return redirect(url_for("create_job", client_id=client.id) if next_page == "job" else url_for("client_detail", client_id=client.id))
    return render_template("client_form.html", client=None, form={})


@app.route("/clients/<int:client_id>")
@login_required
def client_detail(client_id):
    return render_template("client_detail.html", client=db.get_or_404(Client, client_id))


@app.route("/clients/<int:client_id>/edit", methods=["GET", "POST"])
@login_required
def edit_client(client_id):
    client = db.get_or_404(Client, client_id)
    if request.method == "POST":
        check_csrf()
        error = populate_client_from_form(client)
        if error:
            flash(error, "error")
            return render_template("client_form.html", client=client, form=request.form), 400
        db.session.commit()
        flash(f'Updated "{client.full_name}".', "success")
        return redirect(url_for("client_detail", client_id=client.id))
    return render_template("client_form.html", client=client, form={})


@app.route("/clients/<int:client_id>/delete", methods=["POST"])
@login_required
def delete_client(client_id):
    check_csrf()
    client = db.get_or_404(Client, client_id)
    if client.jobs:
        flash(f'"{client.full_name}" has job records and cannot be deleted.', "error")
    else:
        name = client.full_name
        db.session.delete(client)
        db.session.commit()
        flash(f'Deleted client "{name}".', "success")
    return redirect(url_for("clients"))


@app.route("/jobs")
@login_required
def jobs():
    tab = request.args.get("tab", "active")
    if tab not in {"in_works", "quoted", "active", "completed", "archived", "all"}:
        tab = "active"
    search = request.args.get("q", "").strip()
    # 1.64.1 (the user, Dec 9, 2026: "switching tabs to quoted jobs takes forever ... this should just be listing out a database
    # table"): the tabs are counted by the database (job_bucket_sql) and only the open tab's jobs are loaded, without their quotes,
    # visits, expenses, Jobber records or the client's other jobs.
    bucket = job_bucket_sql()
    where = []
    if search:
        like = f"%{search}%"
        where.append(db.or_(Job.title.ilike(like), Job.description.ilike(like), Client.first_name.ilike(like), Client.last_name.ilike(like), Job.address_line1.ilike(like)))
    counted = dict(db.session.query(bucket, db.func.count(Job.id)).select_from(Job).join(Client, Job.client_id == Client.id).filter(*where).group_by(bucket).all())
    counts = {key: counted.get(key, 0) for key in ("in_works", "quoted", "active", "completed", "archived")}
    counts["all"] = sum(counts.values()) - counts["archived"]
    rows = (db.session.query(Job, bucket).join(Client, Job.client_id == Client.id).filter(*where)
            .filter(bucket != "archived" if tab == "all" else bucket == tab)
            .options(db.contains_eager(Job.client).lazyload(Client.jobs), db.contains_eager(Job.client).defer(Client.jobber_raw), db.joinedload(Job.assigned_user), db.selectinload(Job.invoices),
                     db.lazyload(Job.schedule_visits), db.lazyload(Job.visits), db.lazyload(Job.expenses),
                     db.defer(Job.jobber_raw), db.defer(Job.description), db.defer(Job.internal_notes))
            .order_by(Job.updated_at.desc()).all())
    shown_jobs = []
    for job, job_bucket in rows:
        job.board_bucket = job_bucket
        shown_jobs.append(job)
    shown_jobs = order_by_schedule(shown_jobs, done=tab in ("completed", "archived"))
    return render_template("jobs.html", jobs=shown_jobs, tab=tab, counts=counts, search=search, today=pa_today())


def board_dates(jobs):
    """{job id: [(when, what)]}: every day a job is on the schedule, in Pennsylvania's time: its site review, its quote presentation,
    its run of work days (unless its visits came from Jobber, as on the schedule) and its visits not done yet. Two queries for any
    number of jobs (the visits read only their job, time and name)."""
    found = {job.id: [] for job in jobs}
    ids = list(found)
    jobber_jobs, visits = set(), []
    for start in range(0, len(ids), 500):
        chunk = ids[start:start + 500]
        jobber_jobs.update(job_id for (job_id,) in db.session.query(JobScheduleVisit.job_id).filter(JobScheduleVisit.job_id.in_(chunk), JobScheduleVisit.jobber_id != "").distinct())
        visits += db.session.query(JobScheduleVisit.job_id, JobScheduleVisit.start_at, JobScheduleVisit.title).filter(
            JobScheduleVisit.job_id.in_(chunk), JobScheduleVisit.start_at.isnot(None), JobScheduleVisit.completed_at.is_(None)).all()
    for job_id, start_at, title in visits:
        found[job_id].append((to_local(start_at), re.sub(r"\s*·\s*day \d+/\d+$", "", title or "") or "Visit"))
    for job in jobs:
        if job.review_at:
            found[job.id].append((job.review_at, "Site review"))
        if job.quote_presentation_at:
            found[job.id].append((job.quote_presentation_at, "Quote presentation"))
        if job.work_start_date and job.id not in jobber_jobs:
            start_time = datetime.strptime(job.work_start_time, "%H:%M").time() if re.fullmatch(r"\d\d:\d\d", job.work_start_time or "") else datetime.min.time()
            days = max(job.duration_days or 1, 1)
            for offset in range(days):
                found[job.id].append((datetime.combine(job.work_start_date + timedelta(days=offset), start_time), "Work" if days == 1 else f"Work day {offset + 1}/{days}"))
    return found


def order_by_schedule(jobs, done=False, today=None):
    """1.92.0 (the user, Dec 14, 2026: "Jobs on the job screen in all tabs should be top down based on when they're scheduled"): the
    job board in schedule order. Open tabs: what is on the schedule from today on, soonest first; then jobs whose days have all passed,
    the most recent first; then jobs with no day, newest first. Completed and Archived: the last day each was scheduled, newest first.
    Each job gets `board_when` (when, what, is_today, passed) for its row, the day it is sorted by, or None."""
    today = today or pa_today()
    dates = board_dates(jobs)
    keyed = []
    for job in jobs:
        days = sorted(dates.get(job.id, []), key=lambda d: d[0])
        coming = [d for d in days if d[0].date() >= today]
        pick = (coming[0] if coming and not done else days[-1]) if days else None
        job.board_when = {"when": pick[0], "what": pick[1], "is_today": pick[0].date() == today, "passed": pick[0].date() < today} if pick else None
        stamp = (job.updated_at or job.created_at).timestamp() if (job.updated_at or job.created_at) else 0
        if pick is None:
            key = (2, -stamp)
        elif done or pick[0].date() < today:
            key = (1, -pick[0].timestamp(), -stamp)
        else:
            key = (0, pick[0].timestamp(), -stamp)
        keyed.append((key, job))
    keyed.sort(key=lambda pair: pair[0])
    return [job for _, job in keyed]


def job_bucket_sql():
    """Job.bucket, worked out by the database (the same order of rules), so the job board never loads every job to count it."""
    confirmed = db.exists().where(Quote.job_id == Job.id, Quote.status == "confirmed")
    picked = db.exists().where(JobMaterialOrder.job_id == Job.id, JobMaterialOrder.quote_option_id.isnot(None))
    return db.case(
        (Job.archived_at.isnot(None), "archived"),
        (Job.status.in_(("completed", "declined")), "completed"),
        (Job.status.in_(("approved", "scheduled", "active")), "active"),
        (picked, "active"),
        (confirmed, "quoted"),
        (Job.jobber_quote_status.in_(("awaiting_response", "changes_requested")), "quoted"),
        else_="in_works")


JOB_ARCHIVE_REASONS = ["Customer didn't want it", "Went with another contractor", "Price was too high", "Couldn't reach the customer",
                       "Duplicate job", "Other"]


@app.route("/jobs/<int:job_id>/archive", methods=["POST"])
@login_required
def archive_job(job_id):
    """Archive a job with a reason: it moves to the Archived tab and out of every open list. Nothing about it is deleted."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    reason = request.form.get("reason", "").strip()
    details = request.form.get("details", "").strip()
    if reason not in JOB_ARCHIVE_REASONS:
        reason = ""
    if reason == "Other" and details:
        reason = ""
    said = " — ".join(part for part in (reason, details) if part)[:400]
    if not said:
        flash("Pick or type why this job is being archived.", "error")
        return redirect(url_for("job_detail", job_id=job.id) + "#archive")
    job.archived_at = datetime.utcnow()
    job.archive_reason = said
    job.archived_by_user_id = current_user.id
    db.session.commit()
    flash(f'Archived "{job.title}": {said}. It is on the Archived tab.', "success")
    return redirect(url_for("jobs", tab="archived"))


@app.route("/jobs/<int:job_id>/unarchive", methods=["POST"])
@login_required
def unarchive_job(job_id):
    """Bring an archived job back where it was (its status never changed); the reason is kept in its notes."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    if job.archived_at:
        stamp = job.archived_at.strftime("%b %-d, %Y")
        note = f"Archived {stamp}: {job.archive_reason}. Brought back {datetime.utcnow().strftime('%b %-d, %Y')}."
        job.internal_notes = (job.internal_notes + "\n" + note).strip() if job.internal_notes else note
        job.archived_at = None
        job.archive_reason = ""
        job.archived_by_user_id = None
        db.session.commit()
        flash(f'"{job.title}" is back on the job board.', "success")
    return redirect(url_for("job_detail", job_id=job.id))


@app.route("/jobs/new", methods=["GET", "POST"])
@login_required
def create_job():
    if db.session.query(Client.id).first() is None:
        flash("Add a client before creating a job.", "error")
        return redirect(url_for("create_client", next="job"))
    if request.method == "POST":
        check_csrf()
        job = Job()
        error = populate_job_from_form(job)
        if error:
            flash(error, "error")
            return render_job_form(None, request.form), 400
        job.job_number = next_job_number()
        db.session.add(job)
        db.session.commit()
        flash(f'Created job "{job.title}".', "success")
        return redirect(url_for("job_detail", job_id=job.id))
    return render_job_form(None, {}, request.args.get("client_id", type=int))


def render_job_form(job, form, client_id=None):
    """The job form names ONE client (the one picked, the job's, or ?client_id=); everyone else is found by typing
    (client_lookup). It never loads the whole client list: with Jobber's clients and their jobs that was slow enough to fail."""
    picked = str(form.get("client_id", "") or "")
    if picked.isdigit():
        client = db.session.get(Client, int(picked))
    elif job is not None:
        client = job.client
    else:
        client = db.session.get(Client, client_id) if client_id else None
    return render_template("job_form.html", job=job, form=form, client=client, users=User.query.order_by(User.username).all(),
                           statuses=JOB_STATUSES)


CLIENT_LOOKUP_LIMIT = 12


def client_card(client):
    return {"id": client.id, "name": client.full_name, "email": client.email or "", "phone": client.phone or "",
            "line1": client.address_line1 or "", "line2": client.address_line2 or "", "city": client.city or "",
            "state": client.state or "", "postal": client.postal_code or "", "address": client.primary_address}


@app.route("/clients/lookup")
@login_required
def client_lookup():
    """Clients matching what was typed (name, company, email, phone, street), best first, a few at a time."""
    words = request.args.get("q", "").split()[:5]
    if not words:
        return jsonify({"clients": []})
    query = Client.query.options(db.noload(Client.jobs), db.defer(Client.jobber_raw), db.defer(Client.notes))
    for word in words:
        like = f"%{word}%"
        digits = re.sub(r"\D", "", word)
        terms = [Client.first_name.ilike(like), Client.last_name.ilike(like), Client.company_name.ilike(like),
                 Client.email.ilike(like), Client.address_line1.ilike(like), Client.city.ilike(like)]
        if len(digits) >= 3:
            terms.append(db.func.replace(db.func.replace(db.func.replace(db.func.replace(Client.phone, "-", ""), " ", ""), "(", ""), ")", "").ilike(f"%{digits}%"))
        query = query.filter(db.or_(*terms))
    first = words[0]
    starts = db.case((db.or_(Client.last_name.ilike(f"{first}%"), Client.first_name.ilike(f"{first}%"), Client.company_name.ilike(f"{first}%")), 0), else_=1)
    found = query.order_by(starts, db.func.lower(Client.last_name), db.func.lower(Client.first_name)).limit(CLIENT_LOOKUP_LIMIT).all()
    return jsonify({"clients": [client_card(c) for c in found]})


# ---------------- Take a call (1.62.0) ----------------
# The user, Dec 9, 2026: "a sidebar page for our crm who takes calls all day. she can quickly type a client name or select one.
# enter an address have it show a live map and how far away it is, and be able to enter a description about what theyre calling
# about. this would make a client and a job under that client. it all has to be on one page that isnt scrollable".

CALL_SOURCE = "Phone call"


def dispatch_coords(look_up=True):
    """The shop's (lat, lon), kept in Settings for the address it was found for; looked up (Census) only when it changed and
    look_up is True. None when unknown. Never called on a page load."""
    address = get_dispatch_address()
    kept = db.session.get(CompanySetting, "dispatch_coords")
    try:
        data = json.loads(kept.value) if kept else {}
    except ValueError:
        data = {}
    if data.get("address") == address and "lat" in data:
        return float(data["lat"]), float(data["lon"])
    if not look_up:
        return None
    db.session.commit()                       # never hold the database while the map service answers
    lat, lon = geocode_us_address(address)
    set_company_setting("dispatch_coords", json.dumps({"address": address, "lat": lat, "lon": lon}))
    db.session.commit()
    return lat, lon


def drive_from_shop(lat, lon, shop):
    """(minutes, road miles) from the shop to a point: the same estimate as calculate_estimated_drive_time."""
    lat1, lat2 = math.radians(shop[0]), math.radians(lat)
    haversine = math.sin(math.radians(lat - shop[0]) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(math.radians(lon - shop[1]) / 2) ** 2
    haversine = min(max(haversine, 0), 1)
    straight = 3958.7613 * 2 * math.atan2(math.sqrt(haversine), math.sqrt(1 - haversine))
    miles = straight * max(get_numeric_setting("travel_road_factor", 1.25), 1)
    return miles / max(get_numeric_setting("travel_average_speed", 45), 1) * 60, miles


def call_point(form):
    """The (lat, lon) the page sent for the picked address, or None."""
    try:
        lat, lon = float(form.get("lat", "")), float(form.get("lon", ""))
    except (TypeError, ValueError):
        return None
    return (lat, lon) if -90 <= lat <= 90 and -180 <= lon <= 180 and (lat or lon) else None


def split_name(name):
    words = name.split()
    if not words:
        return "", ""
    return (words[0], " ".join(words[1:])) if len(words) > 1 else (words[0], "")


@app.route("/calls", methods=["GET", "POST"])
@login_required
def take_call():
    """One screen for the person on the phone: the caller (picked or new), where the work is (with a live map and how far it
    is), and what they're calling about. Saving makes the client (when new) and a job under them, then clears for the next call."""
    if not (current_user.can("view_clients") and current_user.can("view_jobs")):
        abort(403)
    form, made = {}, None
    if request.method == "POST":
        check_csrf()
        form = request.form
        error = None
        client_id = form.get("client_id", "")
        client = db.session.get(Client, int(client_id)) if client_id.isdigit() else None
        name = " ".join(form.get("client_name", "").split())[:200]
        line1, city = form.get("address_line1", "").strip()[:180], form.get("city", "").strip()[:100]
        state, postal = (form.get("state", "").strip() or "PA")[:40], form.get("postal_code", "").strip()[:20]
        about = form.get("description", "").strip()
        title = " ".join(form.get("title", "").split())[:180]
        if client is None and not name:
            error = "Type the caller's name, or pick them from the list."
        elif not line1 or not city:
            error = "Type the street address and city (pick it from the list to fill the rest)."
        elif not about and not title:
            error = "Say what they're calling about."
        if error:
            flash(error, "error")
            return render_template("take_call.html", form=form, made=None, shop=get_dispatch_address()), 400
        if client is None:
            first, last = split_name(name)
            client = Client(first_name=first, last_name=last, phone=form.get("phone", "").strip()[:50], email=form.get("email", "").strip()[:180],
                            address_line1=line1, address_line2=form.get("address_line2", "").strip()[:180], city=city, state=state,
                            postal_code=postal, lead_source=CALL_SOURCE)
            db.session.add(client)
        else:
            if not client.phone and form.get("phone", "").strip():
                client.phone = form.get("phone", "").strip()[:50]
            if not client.email and form.get("email", "").strip():
                client.email = form.get("email", "").strip()[:180]
            if not client.address_line1:
                client.address_line1, client.city, client.state, client.postal_code = line1, city, state, postal
        if not title:
            first_line = about.splitlines()[0].strip()
            title = (first_line[:77].rsplit(" ", 1)[0] + "…") if len(first_line) > 80 else first_line
        job = Job(client=client, title=title or f"Call from {client.full_name}", description=about, address_line1=line1,
                  address_line2=form.get("address_line2", "").strip()[:180], city=city, state=state, postal_code=postal,
                  status="new_request", job_number=next_job_number(),
                  internal_notes=f"Taken on a call by {current_user.username}, {to_local(datetime.utcnow()).strftime('%b %-d, %Y at %-I:%M %p')}.")
        point, shop = call_point(form), dispatch_coords(look_up=False)
        if point and shop:
            job.drive_minutes, job.drive_distance_miles = drive_from_shop(point[0], point[1], shop)
            job.drive_checked_at = datetime.utcnow()
        db.session.add(job)
        db.session.commit()
        flash(f'Saved: {client.full_name}, job #{job.job_number} "{job.title}". Ready for the next call.', "success")
        return redirect(url_for("take_call", made=job.id))
    made_id = request.args.get("made", type=int)
    made = db.session.get(Job, made_id) if made_id else None
    return render_template("take_call.html", form=form, made=made, shop=get_dispatch_address())


@app.route("/calls/distance", methods=["POST"])
@login_required
def call_distance():
    """How far a point (the picked address) is from the shop. A network call only the first time (the shop's own place)."""
    check_csrf()
    point = call_point(request.form)
    if point is None:
        return jsonify({"error": "No place to measure to."}), 400
    try:
        shop = dispatch_coords()
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        return jsonify({"error": "Couldn't find the shop's address on the map (%s)." % " ".join(str(exc).split())[:160]}), 503
    minutes, miles = drive_from_shop(point[0], point[1], shop)
    return jsonify({"miles": round(miles, 1), "minutes": round(minutes), "from": get_dispatch_address()})


@app.route("/jobs/<int:job_id>")
@login_required
def job_detail(job_id):
    job = db.get_or_404(Job, job_id)
    return render_template("job_detail.html", job=job, archive_reasons=JOB_ARCHIVE_REASONS,
                           terms_choices=list(billing.TERMS.items()), materials_state=job_materials(job), plan_levels=plan_levels(job.kind), today=pa_today(),
                           plan_charge_text=plan_charge_text)


def preferred_supplier_snapshot(price_item):
    if not price_item or not price_item.supplier_parts:
        return "", ""
    supplier_part = next((row for row in price_item.supplier_parts if "cooper" in canonical_item_name(row.supplier)), price_item.supplier_parts[0])
    return supplier_part.supplier, supplier_part.part_number


def build_material_order_from_option(order, option):
    """Copy an accepted quote option into a job-owned, editable material list."""
    order.items.clear()
    grouped = {}

    def add_item(price_item, name, quantity, unit, unit_price, supplier, part_number, source):
        if quantity <= 0:
            return
        key = ("catalog", price_item.id) if price_item else ("snapshot", canonical_item_name(name), unit.casefold(), canonical_part_number(part_number))
        existing = grouped.get(key)
        if existing:
            existing.quantity += quantity
            sources = [value.strip() for value in existing.source_services.split(";") if value.strip()]
            if source and source not in sources:
                sources.append(source)
                existing.source_services = "; ".join(sources)
            return
        row = JobMaterialOrderItem(
            price_item=price_item,
            name=name,
            quantity=quantity,
            unit=unit or "ea",
            unit_price=max(unit_price or 0, 0),
            supplier=supplier,
            part_number=part_number,
            source_services=source,
            position=len(grouped),
        )
        order.items.append(row)
        grouped[key] = row

    for quote_line in option.lines:
        multiplier = max(quote_line.multiplier or 0, 0)
        if quote_line.service and quote_line.parts:
            for part in quote_line.parts:
                supplier, part_number = preferred_supplier_snapshot(part.price_item)
                add_item(part.price_item, part.name, (part.quantity or 0) * multiplier, part.unit, part.unit_price, supplier, part_number, quote_line.service_name)
        elif quote_line.service:
            for service_item in quote_line.service.items:
                catalog = service_item.catalog_item
                supplier, part_number = preferred_supplier_snapshot(catalog)
                add_item(
                    catalog,
                    service_item.current_name,
                    (service_item.quantity or 0) * multiplier,
                    service_item.current_unit,
                    service_item.current_unit_price,
                    supplier,
                    part_number,
                    quote_line.service_name,
                )
        elif quote_line.price_item:
            supplier, part_number = preferred_supplier_snapshot(quote_line.price_item)
            add_item(
                quote_line.price_item,
                quote_line.price_item.name,
                multiplier,
                quote_line.price_item.unit,
                quote_line.material_unit_price if quote_line.material_unit_price is not None else quote_line.price_item.price,
                supplier,
                part_number,
                "Individual quote item",
            )
        elif quote_line.manual_priced and (quote_line.material_unit_price or 0) > 0:
            add_item(None, quote_line.service_name, multiplier, "ea", quote_line.material_unit_price, "", "", "Manual quote line")


@app.route("/jobs/<int:job_id>/accepted-option", methods=["POST"])
@login_required
def select_job_quote_option(job_id):
    check_csrf()
    job = db.get_or_404(Job, job_id)
    option = db.session.get(QuoteOption, request.form.get("option_id", type=int))
    if not option or option.quote.job_id != job.id or option.quote.status != "confirmed":
        flash("Select an option from a confirmed quote for this job.", "error")
        return redirect(url_for("job_detail", job_id=job.id))
    order = job.material_order or JobMaterialOrder(job=job)
    db.session.add(order)
    order.quote_option = option
    order.selected_by = current_user
    order.selected_at = datetime.utcnow()
    order.status = "draft"
    order.cart_ready_at = None
    build_material_order_from_option(order, option)
    if job.status not in {"approved", "scheduled", "active", "completed"}:
        job.status = "approved"          # the client picked an option: the quote is approved
    db.session.commit()
    flash(f'{option.tier} selected. The job material order is ready to review.', "success")
    return redirect(url_for("job_material_order", job_id=job.id))


@app.route("/jobs/<int:job_id>/materials")
@login_required
def job_material_order(job_id):
    job = db.get_or_404(Job, job_id)
    if not job.material_order:
        flash("Choose the customer’s accepted quote option first.", "error")
        return redirect(url_for("job_detail", job_id=job.id))
    order = job.material_order
    sync_cart_state(order)
    lines, left_out = cooper_cart_lines(order)
    run = PriceSyncRun.query.filter_by(batch_id=order.cart_batch_id).first() if order.cart_batch_id else None
    return render_template("job_material_order.html", job=job, order=order, cart_lines=lines, cart_left_out=left_out, next_cart_name=cart_name_for(job),
                           cart_run=run, cart_line_ids={line["order_item_id"]: line["part_number"] for line in lines},
                           update_run=PriceSyncRun.query.filter_by(batch_id=order.update_batch_id).first() if order.update_batch_id else None,
                           unconfirmed_names=sorted({item.price_item.name for item in order.items if item.price_item and item.price_item.category == UNCONFIRMED}),
                           materials_state=job_materials(job))


# ---------------- Where the materials are (1.69.0) ----------------
# The user's notes (Dec 10, 2026): "Be able to see where everything was ordered from to see if things are delivered and their estimated
# delivery date. Cant schedule until all materials arrive." Each material on a job's order keeps where it was ordered (supplier), the
# order number, when, the expected day and when it arrived. The work is scheduled only once every material is here (or someone ticks
# Schedule anyway). Nothing here talks to a supplier.

def materials_counts(job_ids):
    """{job_id: (materials, ordered, arrived, latest expected day of what is still out)} in one query."""
    if not job_ids:
        return {}
    rows = (db.session.query(JobMaterialOrder.job_id, db.func.count(JobMaterialOrderItem.id),
                             db.func.count(JobMaterialOrderItem.ordered_at), db.func.count(JobMaterialOrderItem.arrived_at),
                             db.func.max(db.case((JobMaterialOrderItem.arrived_at.is_(None), JobMaterialOrderItem.eta), else_=None)))
            .join(JobMaterialOrderItem, JobMaterialOrderItem.order_id == JobMaterialOrder.id)
            .filter(JobMaterialOrder.job_id.in_(list(job_ids))).group_by(JobMaterialOrder.job_id).all())
    return {job_id: (total, ordered, arrived, eta) for job_id, total, ordered, arrived, eta in rows}


def materials_words(counts):
    """One line for a job's materials: what the office and the schedule read."""
    if not counts or not counts[0]:
        return {"ready": True, "words": "", "total": 0, "arrived": 0, "ordered": 0, "eta": None}
    total, ordered, arrived, eta = counts
    eta = eta if isinstance(eta, date) or eta is None else date.fromisoformat(str(eta)[:10])
    if arrived >= total:
        words = f"All {total} materials are here"
    elif ordered < total:
        words = f"{arrived} of {total} materials here · {total - ordered} not ordered yet"
    else:
        words = f"{arrived} of {total} materials here" + (f" · expected by {eta.strftime('%b %-d')}" if eta else "")
    return {"ready": arrived >= total, "words": words, "total": total, "arrived": arrived, "ordered": ordered, "eta": eta}


def job_materials(job):
    return materials_words(materials_counts([job.id]).get(job.id))


def parse_day(value):
    value = (value or "").strip()
    if not value:
        return None
    return date.fromisoformat(value)


@app.route("/jobs/<int:job_id>/materials/deliveries", methods=["POST"])
@login_required
def save_material_deliveries(job_id):
    """Where each material was ordered, its order number, when, the expected day, and whether it is here."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    order = job.material_order
    if not order:
        abort(404)
    rows = {item.id: item for item in order.items}
    arrived = {int(v) for v in request.form.getlist("arrived") if str(v).isdigit()}
    try:
        for index, raw_id in enumerate(request.form.getlist("deliv_id[]")):
            item = rows.get(int(raw_id)) if str(raw_id).isdigit() else None
            if item is None:
                continue
            pick = lambda name: (request.form.getlist(name + "[]") + [""] * (index + 1))[index]      # noqa: E731
            item.supplier = pick("deliv_supplier").strip()[:100]
            item.order_ref = pick("deliv_ref").strip()[:120]
            item.ordered_at = parse_day(pick("deliv_ordered"))
            item.eta = parse_day(pick("deliv_eta"))
            item.tracking = pick("deliv_tracking").strip()[:300]
            if item.id in arrived and not item.arrived_at:
                item.arrived_at = datetime.utcnow()
                item.ordered_at = item.ordered_at or pa_today()
            elif item.id not in arrived:
                item.arrived_at = None
        everyone = request.form.get("all", "")
        if everyone in ("ordered", "arrived"):
            supplier, ref = request.form.get("all_supplier", "").strip()[:100], request.form.get("all_ref", "").strip()[:120]
            on, eta = parse_day(request.form.get("all_ordered")) or pa_today(), parse_day(request.form.get("all_eta"))
            for item in order.items:
                if everyone == "ordered" and not item.ordered_at:
                    item.ordered_at = on
                    item.supplier = item.supplier or supplier       # a supplier typed on the row stays
                    item.order_ref = item.order_ref or ref
                    item.eta = eta or item.eta
                if everyone == "arrived" and not item.arrived_at:
                    item.arrived_at = datetime.utcnow()
                    item.ordered_at = item.ordered_at or pa_today()
    except ValueError:
        db.session.rollback()
        flash("A date could not be read. Use the date boxes.", "error")
        return redirect(url_for("job_material_order", job_id=job.id) + "#deliveries")
    db.session.commit()
    state = job_materials(job)
    flash("Saved. " + state["words"] + ("." if state["words"] else ""), "success")
    return redirect(url_for("job_material_order", job_id=job.id) + "#deliveries")


@app.route("/materials")
@login_required
def materials_waiting():
    """Every open job with materials still out: where they were ordered, what is here, when the rest is expected."""
    jobs = (Job.query.join(JobMaterialOrder, JobMaterialOrder.job_id == Job.id).join(Client, Job.client_id == Client.id, isouter=True)
            .options(db.contains_eager(Job.client).lazyload(Client.jobs), db.defer(Job.jobber_raw), db.lazyload(Job.schedule_visits),
                     db.lazyload(Job.visits), db.lazyload(Job.expenses))
            .filter(*OPEN_JOB).order_by(Job.updated_at.desc()).limit(400).all())
    counts = materials_counts([j.id for j in jobs])
    states = {j.id: materials_words(counts.get(j.id)) for j in jobs}
    waiting = [j for j in jobs if states[j.id]["total"] and not states[j.id]["ready"]]
    today = pa_today()
    out = {}
    for item in (JobMaterialOrderItem.query.join(JobMaterialOrder).options(db.contains_eager(JobMaterialOrderItem.order))
                 .filter(JobMaterialOrder.job_id.in_([j.id for j in waiting] or [0]), JobMaterialOrderItem.arrived_at.is_(None))
                 .order_by(JobMaterialOrderItem.position)):
        out.setdefault(item.order.job_id, []).append(item)
    rows = []
    for job in waiting:
        items = out.get(job.id, [])
        rows.append({"job": job, "state": states[job.id], "out": items, "suppliers": sorted({i.supplier for i in items if i.supplier}),
                     "late": sum(1 for i in items if i.eta and i.eta < today)})
    rows.sort(key=lambda r: (-r["late"], r["state"]["eta"] or date.max))
    return render_template("materials_waiting.html", rows=rows, today=today)


def sync_cart_state(order):
    """A cart run the listener never finished (it failed, was cancelled or went quiet) shows as failed on the order."""
    if not order or order.cart_status not in ("queued", "running") or not order.cart_batch_id:
        return
    expire_stale_cooper_runs()
    run = PriceSyncRun.query.filter_by(batch_id=order.cart_batch_id).first()
    if run is None or run.status in ("failed", "cancelled"):
        order.cart_status = "failed"
        order.cart_message = (run.error_message if run and run.error_message else "The office listener stopped before the cart was finished.")[:400]
        db.session.commit()


@app.route("/jobs/<int:job_id>/materials/update", methods=["POST"])
@login_required
def update_job_material_order(job_id):
    check_csrf()
    job = db.get_or_404(Job, job_id)
    order = job.material_order
    if not order:
        abort(404)
    item_ids = request.form.getlist("item_id[]")
    names = request.form.getlist("item_name[]")
    quantities = request.form.getlist("item_quantity[]")
    units = request.form.getlist("item_unit[]")
    prices = request.form.getlist("item_unit_price[]")
    suppliers = request.form.getlist("item_supplier[]")
    part_numbers = request.form.getlist("item_part_number[]")
    notes = request.form.getlist("item_notes[]")
    remove_ids = {value for value in request.form.getlist("remove_item_id[]")}
    rows = {str(item.id): item for item in order.items}
    try:
        for index, item_id in enumerate(item_ids):
            item = rows.get(item_id)
            if not item:
                continue
            if item_id in remove_ids:
                order.items.remove(item)
                continue
            name = names[index].strip()
            quantity = float(quantities[index])
            unit_price = float(prices[index])
            if not name or quantity <= 0 or unit_price < 0:
                raise ValueError
            item.name = name
            item.quantity = quantity
            item.unit = units[index].strip() or "ea"
            item.unit_price = unit_price
            item.supplier = suppliers[index].strip()
            item.part_number = part_numbers[index].strip()
            item.notes = notes[index].strip()
    except (ValueError, IndexError):
        db.session.rollback()
        flash("Every kept material needs a name, a quantity greater than zero, and a non-negative price.", "error")
        return redirect(url_for("job_material_order", job_id=job.id))
    for position, item in enumerate(order.items):
        item.position = position
    order.status = "draft"
    order.cart_ready_at = None
    db.session.commit()
    flash("Material order changes saved.", "success")
    return redirect(url_for("job_material_order", job_id=job.id))


@app.route("/jobs/<int:job_id>/materials/add", methods=["POST"])
@login_required
def add_job_material_order_item(job_id):
    check_csrf()
    job = db.get_or_404(Job, job_id)
    order = job.material_order
    if not order:
        abort(404)
    name = request.form.get("name", "").strip()
    try:
        quantity = float(request.form.get("quantity", "1"))
        unit_price = float(request.form.get("unit_price", "0"))
    except ValueError:
        quantity = 0
        unit_price = -1
    if not name or quantity <= 0 or unit_price < 0:
        flash("Enter an item name, quantity greater than zero, and a non-negative price.", "error")
        return redirect(url_for("job_material_order", job_id=job.id))
    price_item_id = request.form.get("price_item_id", type=int)
    price_item = db.session.get(PriceItem, price_item_id) if price_item_id else None
    if price_item and not price_item.active:
        price_item = None
    supplier = request.form.get("supplier", "").strip()
    part_number = request.form.get("part_number", "").strip()
    if price_item:
        name = price_item.name
        unit = price_item.unit
        unit_price = price_item.price
        supplier, part_number = preferred_supplier_snapshot(price_item)
        same = next((row for row in order.items if row.price_item_id == price_item.id), None)
        if same:                                  # already on the list: more of it, not a second line
            same.quantity = round((same.quantity or 0) + quantity, 3)
            material_list_changed(order)
            db.session.commit()
            flash(f'"{name}" was already on the list: it is now {same.quantity:g} {same.unit}.', "success")
            return redirect(url_for("job_material_order", job_id=job.id) + f"#material-{same.id}")
    else:
        unit = request.form.get("unit", "ea").strip() or "ea"
    order.items.append(JobMaterialOrderItem(
        price_item=price_item,
        name=name,
        quantity=quantity,
        unit=unit,
        unit_price=unit_price,
        supplier=supplier,
        part_number=part_number,
        source_services="Added to job order",
        notes=request.form.get("notes", "").strip(),
        position=len(order.items),
    ))
    material_list_changed(order)
    db.session.commit()
    flash(f'Added {quantity:g} {unit} of "{name}" to the order.', "success")
    return redirect(url_for("job_material_order", job_id=job.id) + "#materials")


def material_list_changed(order):
    """The list changed: it is a draft again, and a cart already sent to Cooper no longer matches it (and says so)."""
    order.status = "draft"
    order.cart_ready_at = None
    if order.cart_status in ("saved", "partial", "not_saved"):
        order.cart_message = "The list changed after it went to the Cooper cart. Add all items to the Cooper cart again to update it."


def _order_item(job_id, item_id):
    job = db.get_or_404(Job, job_id)
    order = job.material_order
    item = db.session.get(JobMaterialOrderItem, item_id)
    if not order or item is None or item.order_id != order.id:
        abort(404)
    return job, order, item


MATERIAL_HELP_ROUNDS = 5


def search_sheet_for_ai(query, limit=15):
    """Pricing Sheet items (Unconfirmed included) whose name, part number or category hold every word of the query."""
    words = [w for w in re.split(r"\s+", str(query or "").strip()) if w][:6]
    if not words:
        return []
    rows = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.price > 0)
    for word in words:
        like = f"%{word}%"
        rows = rows.filter(db.or_(PriceItem.name.ilike(like), PriceItem.cooper_part_number.ilike(like), PriceItem.category.ilike(like)))
    return [{"price_item_id": item.id, "name": item.name, "unit": item.unit, "price": round(item.price, 2), "cooper_part_number": item.cooper_part_number,
             "category": item.category} for item in rows.order_by(PriceItem.category == UNCONFIRMED, PriceItem.name).limit(limit).all()]


def suggest_materials(job, description):
    """What material(s) a loose description means, chosen ONLY from the Pricing Sheet: the AI searches it (as many times as
    it needs, a few words each) and answers with Pricing Sheet item ids, a quantity and why. Returns (suggestions, message)."""
    order = job.material_order
    instructions = ("You help an electrician add materials to a job's order. They describe what they need loosely. Find the matching "
                    "item(s) on the company's Pricing Sheet with search_pricing_sheet (a few words at a time; try the trade name, a synonym, a "
                    "size such as 12/2 or 20A, or a Cooper part number; search several times if the first finds nothing). Suggest ONLY items "
                    "the search returned, best match first, at most 5, each with a sensible quantity in the item's own unit and a short "
                    "reason in plain words. If nothing on the Pricing Sheet fits, return no suggestions and say what to add to the Pricing "
                    "Sheet. Never invent an item, a price or a part number.\n\nJOB: " + json.dumps({"title": job.title, "request": job.description})
                    + "\nALREADY ON THE ORDER: " + json.dumps([f"{item.quantity:g} {item.unit} {item.name}" for item in (order.items if order else [])][:40]))
    tools = [{"type": "function", "name": "search_pricing_sheet", "strict": True, "description": "Search the Pricing Sheet. Every word must appear in the item.",
              "parameters": {"type": "object", "properties": {"query": {"type": "string"}}, "required": ["query"], "additionalProperties": False}}]
    schema = {"type": "object", "additionalProperties": False, "required": ["message", "suggestions"], "properties": {
        "message": {"type": "string"},
        "suggestions": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["price_item_id", "quantity", "why"],
                                                   "properties": {"price_item_id": {"type": "integer"}, "quantity": {"type": "number"}, "why": {"type": "string"}}}}}}
    client = OpenAI()
    model = os.environ.get("OPENAI_MODEL", "gpt-5-mini")
    conversation = [{"role": "user", "content": description}]
    seen = set()
    for round_number in range(MATERIAL_HELP_ROUNDS + 1):
        args = {"model": model, "instructions": instructions, "input": conversation,
                "text": {"format": {"type": "json_schema", "name": "material_suggestions", "schema": schema, "strict": True}}}
        if round_number < MATERIAL_HELP_ROUNDS:
            args["tools"] = tools
        response = client.responses.create(**args)
        calls = [item for item in (getattr(response, "output", None) or []) if getattr(item, "type", "") == "function_call"]
        if not calls:
            break
        conversation += [_caleb_item(item) for item in response.output]
        for call in calls:
            try:
                query = json.loads(call.arguments or "{}").get("query", "")
            except ValueError:
                query = ""
            found = search_sheet_for_ai(query)
            seen.update(row["price_item_id"] for row in found)
            conversation.append({"type": "function_call_output", "call_id": call.call_id, "output": json.dumps(found)})
    try:
        answer = json.loads(response.output_text or "{}")
    except ValueError:
        answer = {}
    suggestions = []
    for row in answer.get("suggestions") or []:
        item = db.session.get(PriceItem, row.get("price_item_id") or 0) if isinstance(row, dict) else None
        if item is None or not item.active or item.id not in seen or any(s["id"] == item.id for s in suggestions):
            continue                              # only real items the search actually returned
        try:
            quantity = max(round(float(row.get("quantity") or 1), 3), 0.01)
        except (TypeError, ValueError):
            quantity = 1
        suggestions.append({"id": item.id, "name": item.name, "price": round(item.price, 2), "unit": item.unit, "part": item.cooper_part_number,
                            "quantity": quantity, "why": str(row.get("why") or "")[:240], "image": url_for("static", filename=item.image_path) if item.image_path else "",
                            "unconfirmed": item.category == UNCONFIRMED})
        if len(suggestions) == 5:
            break
    return suggestions, str(answer.get("message") or "")[:400]


@app.route("/jobs/<int:job_id>/materials/suggest", methods=["POST"])
@login_required
def suggest_job_materials(job_id):
    """The "Describe what you need" box: the Pricing Sheet item(s) the AI thinks are meant, to add with one click."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    description = request.form.get("description", "").strip()[:600]
    if not description:
        return jsonify({"suggestions": [], "message": "Describe the material you need."}), 400
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        return jsonify({"suggestions": [], "message": "The AI isn't connected (no OpenAI key), so use the search above."}), 503
    try:
        suggestions, message = suggest_materials(job, description)
    except Exception as error:  # noqa: BLE001
        app.logger.exception("Material suggestion failed")
        return jsonify({"suggestions": [], "message": f"Couldn't find it just now. {describe_ai_error(error)}"}), 502
    if not suggestions and not message:
        message = "Nothing on the Pricing Sheet looks like that. Add it to the Pricing Sheet, or describe it another way."
    return jsonify({"suggestions": suggestions, "message": message})


@app.route("/jobs/<int:job_id>/materials/items/<int:item_id>/remove", methods=["POST"])
@login_required
def remove_job_material_order_item(job_id, item_id):
    """Take one material off the order, at once."""
    check_csrf()
    job, order, item = _order_item(job_id, item_id)
    name = item.name
    order.items.remove(item)
    for position, row in enumerate(order.items):
        row.position = position
    material_list_changed(order)
    db.session.commit()
    flash(f'Removed "{name}" from the order.', "success")
    return redirect(url_for("job_material_order", job_id=job.id) + "#materials")


@app.route("/jobs/<int:job_id>/materials/items/<int:item_id>/quantity", methods=["POST"])
@login_required
def set_job_material_order_quantity(job_id, item_id):
    """Change one material's quantity (saved as it is typed on the page)."""
    check_csrf()
    job, order, item = _order_item(job_id, item_id)
    try:
        quantity = round(float(request.form.get("quantity", "")), 3)
    except ValueError:
        quantity = 0
    wants_json = request.headers.get("X-Requested-With") == "fetch"
    if quantity <= 0:
        if wants_json:
            return jsonify({"ok": False, "error": "The quantity must be more than zero (use Remove to take it off)."}), 400
        flash("The quantity must be more than zero; use Remove to take an item off.", "error")
        return redirect(url_for("job_material_order", job_id=job.id) + "#materials")
    if quantity != item.quantity:
        item.quantity = quantity
        material_list_changed(order)
        db.session.commit()
    if wants_json:
        return jsonify({"ok": True, "quantity": quantity, "total": round(item.total, 2), "order_total": round(order.material_total, 2)})
    return redirect(url_for("job_material_order", job_id=job.id) + f"#material-{item.id}")


@app.route("/jobs/<int:job_id>/materials/update-from-cooper", methods=["POST"])
@login_required
def update_job_materials_from_cooper(job_id):
    """Update from Cooper for the ticked materials: the office listener reads each one's price and picture at Cooper. Pictures
    are saved as they are found; prices come back for review (as on the Pricing Sheet), and once applied the job's list uses them."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    order = job.material_order
    if not order:
        abort(404)
    back = url_for("job_material_order", job_id=job.id)
    ticked = {int(v) for v in request.form.getlist("order_item_id") if str(v).isdigit()}
    chosen = [item for item in order.items if item.id in ticked]
    if not chosen:
        flash("Tick the materials to update from Cooper first.", "error"); return redirect(back)
    sheet = {item.price_item.id: item.price_item for item in chosen if item.price_item and item.price_item.active and (item.price_item.cooper_part_number or "").strip()}
    if not sheet:
        flash("None of the ticked materials has a Cooper part number on the Pricing Sheet, so there is nothing to look up.", "error"); return redirect(back)
    expire_stale_cooper_runs()
    if PriceSyncRun.query.filter(PriceSyncRun.status.in_(("queued", "running"))).first():
        flash("The office listener is busy with another Cooper job. Try again when it finishes.", "error"); return redirect(back)
    skipped = len(chosen) - len(sheet)
    batch = PriceSyncBatch(supplier="cooper", created_by=current_user)
    db.session.add(batch); db.session.flush()
    db.session.add(PriceSyncRun(batch=batch, total=len(sheet), item_ids_json=json.dumps(sorted(sheet)),
                                activity_log=json.dumps([f"Cooper update queued for {len(sheet)} material(s) on job #{job.job_number}"
                                                         + (f" ({skipped} without a Cooper part number left out)" if skipped else "")
                                                         + ": pictures are saved as they are found, prices come back for your review. Waiting for the office listener."])))
    order.update_batch_id = batch.id
    db.session.commit()
    flash(f"Sent to the office listener: {len(sheet)} material(s) to update from Cooper." + (f" {skipped} ticked without a Cooper part number were left out." if skipped else ""), "success")
    return redirect(back + "#cooper-update")


def confirm_sheet_item(sheet, why):
    """An Unconfirmed item becomes a normal Pricing Sheet item, in the sheet category matching Cooper's own (else General)."""
    if not sheet or sheet.category != UNCONFIRMED:
        return False
    categories = {c.lower(): c for (c,) in db.session.query(PriceItem.category).filter(PriceItem.category != UNCONFIRMED).distinct()}
    cooper = re.search(r"Cooper: ([^·]+)", sheet.notes or "")
    sheet.category = categories.get(cooper.group(1).strip().lower(), "General") if cooper else "General"
    sheet.notes = ((sheet.notes or "") + f" · Confirmed {why} by {current_user.username} {datetime.utcnow():%b %-d, %Y}")[:255]
    return True


def confirm_cart_items(order):
    """Sending a list to the Cooper cart confirms every Unconfirmed Pricing Sheet item on it: it becomes a normal item, in
    the sheet's category that matches Cooper's own category when there is one, else General. Returns the names confirmed."""
    categories = {c.lower(): c for (c,) in db.session.query(PriceItem.category).filter(PriceItem.category != UNCONFIRMED).distinct()}
    confirmed = []
    for item in order.items:
        sheet = item.price_item
        if not sheet or sheet.category != UNCONFIRMED or sheet in confirmed:
            continue
        cooper = re.search(r"Cooper: ([^·]+)", sheet.notes or "")
        sheet.category = categories.get(cooper.group(1).strip().lower(), "General") if cooper else "General"
        sheet.notes = ((sheet.notes or "") + f" · Confirmed when sent to the Cooper cart by {current_user.username} {datetime.utcnow():%b %-d, %Y}")[:255]
        confirmed.append(sheet)
    return [sheet.name for sheet in confirmed]


@app.route("/jobs/<int:job_id>/materials/add-to-cart", methods=["POST"])
@login_required
def add_job_material_order_to_cart(job_id):
    """Add all items to the Cooper cart: the office listener puts every item with a Cooper part number in the cart at its
    quantity and saves the cart as Lastname-MAT-JobNumber. Items without a Cooper part number are left out and listed."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    order = job.material_order
    if not order or not order.items:
        flash("Add at least one material before sending it to the Cooper cart.", "error")
        return redirect(url_for("job_material_order", job_id=job.id))
    lines, left_out = cooper_cart_lines(order)
    if not lines:
        flash("None of these materials has a Cooper part number, so there is nothing to put in the Cooper cart.", "error")
        return redirect(url_for("job_material_order", job_id=job.id))
    expire_stale_cooper_runs()
    if PriceSyncRun.query.filter(PriceSyncRun.status.in_(("queued", "running"))).first():
        flash("The office listener is busy with another Cooper job. Try again when it finishes.", "error")
        return redirect(url_for("job_material_order", job_id=job.id))
    name = cart_name_for(job)
    batch = PriceSyncBatch(supplier="cooper", created_by=current_user)
    db.session.add(batch); db.session.flush()
    db.session.add(PriceSyncRun(batch=batch, mode="cart", total=len(lines), cart_json=json.dumps({"job_id": job.id, "order_id": order.id, "cart_name": name, "items": lines}),
                                activity_log=json.dumps([f"Cart queued: {len(lines)} item(s) for job #{job.job_number}, to be saved as {name}. Waiting for the office listener."])))
    order.status = "cart_ready"; order.cart_ready_at = datetime.utcnow()
    order.cart_name, order.cart_batch_id, order.cart_status = name, batch.id, "queued"
    order.cart_message = (f"{len(left_out)} item(s) have no Cooper part number and were left out: " + ", ".join(item.name for item in left_out[:8])) if left_out else ""
    order.cart_results_json = json.dumps([dict(line, status="waiting", message="") for line in lines])
    confirmed = confirm_cart_items(order)
    db.session.commit()
    flash(f"Sent to the office listener: {len(lines)} item(s) go in the Cooper cart, saved as {name}."
          + (f" {len(confirmed)} Unconfirmed item(s) are now normal Pricing Sheet items: {', '.join(confirmed[:6])}{'…' if len(confirmed) > 6 else ''}." if confirmed else ""), "success")
    return redirect(url_for("job_material_order", job_id=job.id) + "#cooper-cart")


def cart_name_for(job):
    """Lastname-MAT-JobNumber (the client's last name, else the company's or first name; letters and digits only)."""
    client = job.client
    last = (client.last_name or client.company_name or client.first_name or "Client") if client else "Client"
    last = re.sub(r"[^A-Za-z0-9]+", "", last.split()[-1] if client and client.last_name else last) or "Client"
    return f"{last}-MAT-{job.job_number or job.id}"


def cooper_cart_lines(order):
    """(lines for the Cooper cart, order items left out). A line is an item with a Cooper part number, at its quantity."""
    lines, left_out = [], []
    for item in order.items:
        part = ""
        if item.price_item and item.price_item.cooper_part_number:
            part = item.price_item.cooper_part_number
        elif item.part_number and "cooper" in canonical_item_name(item.supplier or ""):
            part = item.part_number
        if part and (item.quantity or 0) > 0:
            lines.append({"order_item_id": item.id, "part_number": part.strip(), "name": item.name, "quantity": round(item.quantity, 3), "unit": item.unit or "ea"})
        else:
            left_out.append(item)
    return lines, left_out


def cart_order_for(run):
    try:
        data = json.loads(run.cart_json or "{}")
    except ValueError:
        return None, {}
    return db.session.get(JobMaterialOrder, data.get("order_id") or 0), data


@app.route("/api/local-cooper/commands/<int:batch_id>/cart", methods=["POST"])
@local_cooper_api_required
def local_cooper_cart(batch_id):
    """The listener's report on a cart run: each item added or not, and (when finished) whether the cart was saved."""
    batch = db.get_or_404(PriceSyncBatch, batch_id); run = batch.run
    if run is None or run.mode != "cart" or run.status not in ("queued", "running"):
        return jsonify({"error": "This cart run is no longer active."}), 409
    order, data = cart_order_for(run)
    payload = request.get_json(silent=True) or {}
    results = {row.get("order_item_id"): row for row in (order.cart_results if order else [])}
    for row in payload.get("results") or []:
        if isinstance(row, dict) and row.get("order_item_id") in results:
            results[row["order_item_id"]].update(status=str(row.get("status") or "")[:20], message=str(row.get("message") or "")[:200],
                                                 added_quantity=row.get("added_quantity"))
    added = sum(1 for row in results.values() if row.get("status") == "added")
    run.status = "running"; run.current = added
    message = str(payload.get("message") or "").strip()[:300]
    if message:
        append_sync_log(run, message)
    if order:
        order.cart_results_json = json.dumps(list(results.values()))
        order.cart_status = "running"
    if payload.get("finished"):
        saved = bool(payload.get("saved"))
        problems = [row for row in results.values() if row.get("status") != "added"]
        run.status = "complete"
        if order:
            order.cart_status = ("saved" if not problems else "partial") if saved else "not_saved"
            order.cart_message = (message or ("Saved in the Cooper cart as " + data.get("cart_name", "") if saved else "The cart was not saved."))[:400]
        append_sync_log(run, f"Cart finished: {added} of {len(results)} item(s) added" + (f", saved as {data.get('cart_name')}." if saved else "; the cart was NOT saved."))
    run.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"ok": True, "added": added})


@app.route("/finance")
@login_required
def finance_dashboard():
    period = request.args.get("period", "month")
    today = date.today()
    if period == "week": start = today - timedelta(days=6)
    elif period == "year": start = today - timedelta(days=364)
    elif period == "all": start = date(2000, 1, 1)
    else: period = "month"; start = today - timedelta(days=29)
    jobs = Job.query.filter(Job.status == "completed", Job.updated_at >= datetime.combine(start, datetime.min.time())).order_by(Job.updated_at.desc()).all()
    revenue = sum(job.contract_amount or 0 for job in jobs)
    materials = sum(job.total_material_cost for job in jobs)
    labor = sum(job.labor_cost for job in jobs)
    profit = revenue - materials - labor
    return render_template("finance.html", jobs=jobs, period=period, revenue=revenue, materials=materials, labor=labor, profit=profit)


@app.route("/finance/expenses")
@login_required
def expenses():
    query = Expense.query
    if not current_user.can("view_finance"): query = query.filter_by(submitted_by_user_id=current_user.id)
    return render_template("expenses.html", expenses=query.order_by(Expense.expense_date.desc(), Expense.created_at.desc()).all(), categories=EXPENSE_CATEGORIES, jobs=Job.query.order_by(Job.updated_at.desc()).all(), today=date.today().isoformat())


@app.route("/finance/expenses/new", methods=["POST"])
@login_required
def create_expense():
    check_csrf(); vendor = request.form.get("vendor", "").strip(); category = request.form.get("category", "")
    if not vendor or category not in EXPENSE_CATEGORIES:
        flash("Vendor and a valid expense category are required.", "error"); return redirect(url_for("expenses"))
    try: total = max(float(request.form.get("total", "0")), 0); expense_date = date.fromisoformat(request.form.get("expense_date", date.today().isoformat()))
    except ValueError: flash("Enter a valid total and date.", "error"); return redirect(url_for("expenses"))
    job = db.session.get(Job, request.form.get("job_id", type=int))
    expense = Expense(submitted_by=current_user, job=job, vendor=vendor, total=total, category=category, reimbursable=request.form.get("reimbursable") == "on", notes=request.form.get("notes", "").strip(), expense_date=expense_date)
    upload = request.files.get("receipt")
    if upload and upload.filename:
        extension = os.path.splitext(upload.filename)[1].lower()
        if extension not in {".png", ".jpg", ".jpeg", ".webp", ".pdf"}: flash("Receipt must be an image or PDF.", "error"); return redirect(url_for("expenses"))
        upload_dir = os.path.join(app.static_folder, "uploads", "receipts"); os.makedirs(upload_dir, exist_ok=True)
        expense.receipt_filename = f"{secrets.token_hex(8)}-{secure_filename(upload.filename)}"; upload.save(os.path.join(upload_dir, expense.receipt_filename))
    db.session.add(expense); db.session.commit(); flash("Expense submitted.", "success")
    return redirect(url_for("expenses"))


# ---------------- Quick actions: Upload expense (everyone) ----------------
# The round + on every page. Upload expense: a receipt photo; the AI reads the store, total, date and a likely accounting
# code; the person checks them, says if it's to be reimbursed to them, and links the job (today's job is suggested).
QUICK_EXPENSE_CODES = ["Equipment rental", "Van gas", "Van maintenance", "Materials direct job", "Materials general overhead",
                       "Hotel", "Small tools general overhead"]
RECEIPT_PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".heic", ".heif"}


def todays_jobs(user):
    """The jobs this person is on today, most likely first: their running time-clock job, today's visits, their work days."""
    found = []
    clock = ClockSession.query.filter_by(user_id=user.id, clock_out=None).order_by(ClockSession.clock_in.desc()).first()
    if clock:
        found += [v.job for v in clock.visits if not v.ended_at]
    found += [row["job"] for row in scheduled_today(user)]
    seen, ordered = set(), []
    for job in found:
        if job and job.id not in seen:
            seen.add(job.id); ordered.append(job)
    return ordered


@app.route("/quick/expense-options")
@login_required
def quick_expense_options():
    """What the Upload expense form needs: the accounting codes, today's job(s), and the open jobs to pick from."""
    can_jobs = current_user.can("view_jobs")
    today = todays_jobs(current_user) if can_jobs else []
    open_jobs = Job.query.filter(~Job.status.in_(["completed", "declined"]), Job.archived_at.is_(None)).order_by(Job.updated_at.desc()).limit(150).all() if can_jobs else []
    ids = {j.id for j in today}
    label = lambda j: f"#{j.job_number} · {j.client.full_name} · {j.title}"  # noqa: E731
    return jsonify({"codes": QUICK_EXPENSE_CODES, "today": [{"id": j.id, "label": label(j)} for j in today],
                    "jobs": [{"id": j.id, "label": label(j)} for j in open_jobs if j.id not in ids], "you": current_user.username,
                    "ai": bool(OpenAI is not None and os.environ.get("OPENAI_API_KEY"))})


@app.route("/quick/read-receipt", methods=["POST"])
@login_required
def quick_read_receipt():
    """The AI reads a receipt photo: the store, the total, the date, and the likely accounting code. Nothing is saved."""
    check_csrf()
    photo = request.files.get("receipt")
    if not photo or not photo.filename:
        return jsonify({"ok": False, "error": "Choose a photo of the receipt."}), 400
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        return jsonify({"ok": False, "error": "The AI isn't connected, so fill in the store and total yourself."}), 503
    body = photo.read()
    kind = photo.mimetype if (photo.mimetype or "").startswith("image/") else "image/jpeg"
    schema = {"type": "object", "additionalProperties": False, "required": ["vendor", "total", "date", "code", "summary"],
              "properties": {"vendor": {"type": "string"}, "total": {"type": "number"}, "date": {"type": "string"},
                             "code": {"type": "string", "enum": QUICK_EXPENSE_CODES + [""]}, "summary": {"type": "string"}}}
    try:
        response = OpenAI().responses.create(
            model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
            instructions=("Read this receipt for an electrical contractor. vendor: the store or company. total: the amount paid "
                          "(the grand total, with tax), 0 when you can't read it. date: YYYY-MM-DD or \"\". code: the accounting code "
                          "that fits best (electrical supplies for a job: Materials direct job; supplies not for one job: Materials "
                          "general overhead; gas station fuel: Van gas; repairs or service on a vehicle: Van maintenance; renting equipment: "
                          "Equipment rental; a hotel: Hotel; hand or power tools: Small tools general overhead), or \"\" when unsure. "
                          "summary: a few words on what was bought. Never guess a number you can't read."),
            input=[{"role": "user", "content": [{"type": "input_text", "text": "The receipt:"},
                                                 {"type": "input_image", "image_url": f"data:{kind};base64," + base64.b64encode(body).decode("ascii")}]}],
            text={"format": {"type": "json_schema", "name": "receipt", "schema": schema, "strict": True}})
        found = json.loads(response.output_text)
    except Exception as exc:  # noqa: BLE001
        app.logger.warning("Reading a receipt failed: %s", exc)
        return jsonify({"ok": False, "error": f"Couldn't read the receipt just now; fill it in yourself. {describe_ai_error(exc)}"}), 502
    try:
        when = date.fromisoformat(str(found.get("date") or "")[:10]).isoformat()
    except ValueError:
        when = ""
    total = found.get("total") or 0
    return jsonify({"ok": True, "vendor": str(found.get("vendor") or "")[:180], "total": round(float(total), 2) if total else "",
                    "date": when, "code": found.get("code") if found.get("code") in QUICK_EXPENSE_CODES else "", "summary": str(found.get("summary") or "")[:200]})


@app.route("/quick/expense", methods=["POST"])
@login_required
def quick_expense():
    """Save an expense from Upload expense: anyone can, and it's theirs (a reimbursable one is paid back to them)."""
    check_csrf()
    wants = request.headers.get("X-Requested-With") == "fetch"
    back = request.form.get("next", "")
    back = back if back.startswith("/") and not back.startswith("//") else url_for("dashboard")

    def answer(ok, words, code=200):
        if wants:
            return jsonify({"ok": ok, "message": words}), code
        flash(words, "success" if ok else "error")
        return redirect(back)

    vendor = " ".join(request.form.get("vendor", "").split())[:180]
    code = request.form.get("category", "")
    if not vendor or code not in QUICK_EXPENSE_CODES:
        return answer(False, "Add where it's from and pick an accounting code.", 400)
    try:
        total = round(max(float(request.form.get("total", "") or "x"), 0), 2)
        when = date.fromisoformat(request.form.get("expense_date") or date.today().isoformat())
    except ValueError:
        return answer(False, "Enter the total and a valid date.", 400)
    job = db.session.get(Job, request.form.get("job_id", type=int) or 0) if current_user.can("view_jobs") else None
    reimburse = request.form.get("reimbursable") == "yes"
    notes = " ".join(request.form.get("notes", "").split())[:1000]
    if reimburse:
        notes = (f"Reimburse to {current_user.username}. " + notes).strip()
    expense = Expense(submitted_by=current_user, job=job, vendor=vendor, total=total, category=code, reimbursable=reimburse, notes=notes, expense_date=when)
    photo = request.files.get("receipt")
    if photo and photo.filename:
        extension = os.path.splitext(photo.filename)[1].lower()
        if extension not in RECEIPT_PICTURES | {".pdf"}:
            return answer(False, "The receipt must be a photo or a PDF.", 400)
        folder = os.path.join(app.static_folder, "uploads", "receipts"); os.makedirs(folder, exist_ok=True)
        expense.receipt_filename = f"{secrets.token_hex(8)}-{secure_filename(photo.filename) or 'receipt' + extension}"
        photo.save(os.path.join(folder, expense.receipt_filename))
    db.session.add(expense); db.session.commit()
    return answer(True, f"Expense saved: ${total:,.2f} at {vendor}" + (f" on job #{job.job_number}" if job else "") + (f", to be reimbursed to {current_user.username}." if reimburse else "."))


@app.route("/finance/receipts/<path:filename>")
@login_required
def expense_receipt(filename):
    return send_from_directory(os.path.join(app.static_folder, "uploads", "receipts"), secure_filename(filename))


@app.route("/jobs/<int:job_id>/edit", methods=["GET", "POST"])
@login_required
def edit_job(job_id):
    job = db.get_or_404(Job, job_id)
    if request.method == "POST":
        check_csrf()
        was = job.status
        error = populate_job_from_form(job)
        if error:
            flash(error, "error")
            return render_job_form(job, request.form), 400
        db.session.commit()
        notes = invoices_on_completion(job) if job.status == "completed" and was != "completed" else []
        if notes:
            db.session.commit()
        flash(" ".join([f'Updated job "{job.title}".'] + notes), "success")
        return redirect(url_for("job_detail", job_id=job.id))
    return render_job_form(job, {})


@app.route("/jobs/<int:job_id>/delete", methods=["POST"])
@login_required
def delete_job(job_id):
    check_csrf()
    job = db.get_or_404(Job, job_id)
    title = job.title
    visit_count = JobVisit.query.filter_by(job_id=job.id).count()
    JobVisit.query.filter_by(job_id=job.id).delete(synchronize_session=False)
    Expense.query.filter_by(job_id=job.id).update({"job_id": None})
    QuickQuote.query.filter_by(assigned_job_id=job.id).update({"assigned_job_id": None})
    db.session.delete(job)
    db.session.commit()
    flash(f'Deleted job "{title}" and {visit_count} attached job visit(s). Payroll clock sessions and detached expenses were preserved.', "success")
    return redirect(url_for("jobs"))


JOB_NOTE_PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".heic", ".heif"}
JOB_NOTE_DIR = ("uploads", "job_notes")


@app.route("/jobs/<int:job_id>/notes", methods=["POST"])
@login_required
def add_job_note(job_id):
    """A note on the job: words, pictures, or both."""
    check_csrf()
    job = db.get_or_404(Job, job_id)
    body = request.form.get("body", "").strip()[:5000]
    uploads = [upload for upload in request.files.getlist("photos") if upload and upload.filename]
    pictures = [upload for upload in uploads if os.path.splitext(upload.filename)[1].lower() in JOB_NOTE_PICTURES]
    for upload in uploads:
        if upload not in pictures:
            flash(f'Skipped "{upload.filename}": it is not a picture.', "error")
    if not body and not pictures:
        flash("Write a note or add a picture.", "error")
        return redirect(url_for("job_detail", job_id=job.id) + "#notes")
    note = JobNote(job=job, body=body, created_by=current_user)
    folder = os.path.join(app.static_folder, *JOB_NOTE_DIR)
    os.makedirs(folder, exist_ok=True)
    for upload in pictures:
        stored = f"{secrets.token_hex(10)}-{secure_filename(upload.filename) or 'picture'}"
        upload.save(os.path.join(folder, stored))
        note.photos.append(JobNotePhoto(original_name=upload.filename[:255], stored_name=stored))
    db.session.add(note)
    db.session.commit()
    flash("Note added" + (f" with {len(pictures)} picture{'s' if len(pictures) != 1 else ''}." if pictures else "."), "success")
    return redirect(url_for("job_detail", job_id=job.id) + "#notes")


@app.route("/jobs/<int:job_id>/notes/<int:note_id>/remove", methods=["POST"])
@login_required
def remove_job_note(job_id, note_id):
    """Its writer (or an admin) can take a note off the job."""
    check_csrf()
    note = db.get_or_404(JobNote, note_id)
    if note.job_id != job_id:
        abort(404)
    if note.created_by_id != current_user.id and not (current_user.role and current_user.role.is_admin):
        abort(403)
    db.session.delete(note)
    db.session.commit()
    flash("Note removed.", "success")
    return redirect(url_for("job_detail", job_id=job_id) + "#notes")


@app.route("/jobs/note-photos/<path:filename>")
@login_required
def job_note_photo(filename):
    return send_from_directory(os.path.join(app.static_folder, *JOB_NOTE_DIR), secure_filename(filename))


SCHEDULE_RULES_PROMPT = """You read an electrical contractor's job description for scheduling exceptions only. The office's rules:
the crew starts between 07:00 and 08:00, everything is done by 16:00, Monday to Friday. Change a rule ONLY when the
description says so (for example "customer is home after 10", "can only do Saturdays", "not before the 15th", "must be
done by noon", "after the drywall is up next month"). Otherwise return the office's values. Times are 24-hour HH:MM.
weekdays: Monday = 0 ... Sunday = 6. not_before: YYYY-MM-DD or "" (today is {today}). work_days: how many full days the
work described takes, your honest estimate for a two-person crew (1 for most service calls), 0 when you cannot tell.
review_minutes: how long a site review would take (60 unless it is a big job). why: one short sentence naming what in the
description changed a rule, or "" when nothing did."""


def schedule_rules_from_description(title, description):
    """(rules, note): the scheduling rules for this job. The AI reads the description for exceptions; without an OpenAI
    key (or on any error) the office's rules are used and the note says so."""
    text = " ".join(f"{title or ''}. {description or ''}".split())[:3000]
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY") or len(text) < 3:
        return scheduling.clean_rules(), "Using the usual rules: start 7–8 AM, done by 4 PM, Monday to Friday."
    schema = {"type": "object", "additionalProperties": False,
              "required": ["start_from", "start_to", "day_end", "weekdays", "not_before", "work_days", "review_minutes", "why"],
              "properties": {"start_from": {"type": "string"}, "start_to": {"type": "string"}, "day_end": {"type": "string"},
                             "weekdays": {"type": "array", "items": {"type": "integer"}}, "not_before": {"type": "string"},
                             "work_days": {"type": "integer"}, "review_minutes": {"type": "integer"}, "why": {"type": "string"}}}
    try:
        response = OpenAI().responses.create(model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
                                             instructions=SCHEDULE_RULES_PROMPT.replace("{today}", date.today().isoformat()), input=text,
                                             text={"format": {"type": "json_schema", "name": "schedule_rules", "schema": schema, "strict": True}})
        rules = scheduling.clean_rules(json.loads(response.output_text))
    except Exception as exc:  # noqa: BLE001 — scheduling still works with the usual rules
        app.logger.warning("Schedule rules from the description failed: %s", exc)
        return scheduling.clean_rules(), "Couldn't read the description just now, so these use the usual rules (start 7–8 AM, done by 4 PM, Mon–Fri)."
    return rules, rules["why"] or "Nothing in the description changes the usual rules: start 7–8 AM, done by 4 PM."


def booked_for(person_id, skip_job_id=None):
    """(appointments, work days) already on the schedule for this person (everybody's when nobody is assigned yet)."""
    jobs = Job.query.filter(~Job.status.in_(["completed", "declined"]), Job.archived_at.is_(None))
    if person_id:
        jobs = jobs.filter(Job.assigned_user_id == person_id)
    appointments, busy = [], set()
    for job in jobs.all():
        if job.id == skip_job_id:
            continue
        for when in (job.review_at, job.quote_presentation_at):
            if when:
                appointments.append((when, when + timedelta(hours=1)))
        if job.work_start_date:
            busy.update(job.work_start_date + timedelta(days=offset) for offset in range(max(job.duration_days or 1, 1)))
    return appointments, busy


@app.route("/jobs/schedule-options", methods=["POST"])
@login_required
def job_schedule_options():
    """Suggest times on the job form: open site-review times and work days, found in the real schedule."""
    check_csrf()
    rules, note = schedule_rules_from_description(request.form.get("title", ""), request.form.get("description", ""))
    person = request.form.get("assigned_user_id", type=int)
    appointments, busy = booked_for(person, request.form.get("job_id", type=int))
    typed_days = request.form.get("duration_days", type=int) or 0
    days = typed_days if typed_days > 1 else (rules["work_days"] or typed_days or 1)
    today = date.today()
    return jsonify({"note": note, "who": (db.session.get(User, person).username if person and db.session.get(User, person) else "the whole team"),
                    "review": scheduling.review_slots(rules, appointments, busy, today),
                    "work": scheduling.work_slots(rules, busy, today, days),
                    "work_days": days, "estimated": bool(rules["work_days"] and typed_days <= 1)})


def job_money(job):
    """A job's money for its analytics: revenue, materials, labor, other job expenses and profit, and where each came from."""
    option = job.material_order.quote_option if job.material_order and job.material_order.quote_option else None
    if job.contract_amount:
        revenue, revenue_from = job.contract_amount, "the job's final amount"
    elif option is not None:
        revenue, revenue_from = option.total, f"the accepted quote option ({option.tier})"
    elif job.jobber_raw and (job.jobber.get("job") or {}).get("total"):
        revenue, revenue_from = float((job.jobber.get("job") or {}).get("total") or 0), "Jobber's job total"
    else:
        revenue, revenue_from = 0.0, ""
    receipts = sum(e.total for e in job.expenses if e.category == "Materials direct job")
    if job.material_cost or receipts:
        materials = (job.material_cost or 0) + receipts
        materials_from = "material cost on the job" + (" + material receipts" if receipts else "")
    elif job.material_order:
        materials, materials_from = job.material_order.material_total, "the job's material order (estimated)"
    else:
        materials, materials_from = 0.0, ""
    other = sum(e.total for e in job.expenses if e.category != "Materials direct job")
    people = {}
    for visit in job.visits:
        if not visit.ended_at:
            continue
        user = visit.clock_session.user
        rate = visit.hourly_rate or (user.hourly_rate if user else 0) or 0
        hours = visit.total_seconds / 3600
        row = people.setdefault(user.username if user else "Someone", {"hours": 0.0, "cost": 0.0, "rate": rate})
        row["hours"] += hours; row["cost"] += hours * rate
    labor = sum(row["cost"] for row in people.values())
    profit = revenue - materials - labor - other
    return {"revenue": revenue, "revenue_from": revenue_from, "materials": materials, "materials_from": materials_from, "labor": labor,
            "other": other, "profit": profit, "people": sorted(people.items(), key=lambda kv: -kv[1]["hours"]),
            "hours": sum(row["hours"] for row in people.values()), "margin": (profit / revenue * 100) if revenue else None}


def donut_svg(slices, size=220, hole=0.58):
    """A pie (donut) chart as SVG paths: slices = [(label, value, color)], values > 0."""
    import math
    total = sum(v for _, v, _ in slices if v > 0)
    if total <= 0:
        return ""
    cx = cy = size / 2
    r, r2 = size / 2 - 2, (size / 2 - 2) * hole
    parts, angle = [], -math.pi / 2
    for label, value, color in slices:
        if value <= 0:
            continue
        sweep = 2 * math.pi * value / total
        if sweep >= 2 * math.pi - 1e-6:
            parts.append(f'<circle cx="{cx}" cy="{cy}" r="{(r + r2) / 2:.2f}" fill="none" stroke="{color}" stroke-width="{r - r2:.2f}"><title>{label}</title></circle>')
            break
        end = angle + sweep
        large = 1 if sweep > math.pi else 0
        x1, y1, x2, y2 = cx + r * math.cos(angle), cy + r * math.sin(angle), cx + r * math.cos(end), cy + r * math.sin(end)
        x3, y3, x4, y4 = cx + r2 * math.cos(end), cy + r2 * math.sin(end), cx + r2 * math.cos(angle), cy + r2 * math.sin(angle)
        parts.append(f'<path d="M{x1:.2f},{y1:.2f} A{r},{r} 0 {large} 1 {x2:.2f},{y2:.2f} L{x3:.2f},{y3:.2f} A{r2},{r2} 0 {large} 0 {x4:.2f},{y4:.2f} Z" fill="{color}"><title>{label}</title></path>')
        angle = end
    return f'<svg viewBox="0 0 {size} {size}" class="donut" role="img" aria-hidden="true">{"".join(parts)}</svg>'


@app.route("/jobs/<int:job_id>/analytics")
@login_required
def job_analytics(job_id):
    """View analytics (admins only): where the job's money went."""
    job = db.get_or_404(Job, job_id)
    money = job_money(job)
    loss = money["profit"] < 0
    slices = [("Materials", money["materials"], "#f59e0b"), ("Labor", money["labor"], "#3b82f6"), ("Other job expenses", money["other"], "#a855f7")]
    if not loss:
        slices.append(("Profit", money["profit"], "#22c55e"))
    whole = money["revenue"] if not loss else money["materials"] + money["labor"] + money["other"]
    rows = [(label, value, color, (value / whole * 100) if whole else 0) for label, value, color in slices if value > 0 or label in ("Materials", "Labor", "Profit")]
    return render_template("job_analytics.html", job=job, money=money, chart=donut_svg(slices), rows=rows, loss=loss, whole=whole)


SCHEDULE_WHAT = ["Work", "Site review", "Service call", "Quote presentation", "Inspection"]
SCHEDULE_MAX_DAYS = 20
OPEN_JOB = (~Job.status.in_(["completed", "declined"]), Job.archived_at.is_(None))


def pa_today():
    """Today in Pennsylvania (the server runs on UTC)."""
    return to_local(datetime.utcnow()).date()


def local_to_utc(when):
    """A Pennsylvania wall-clock time (naive) as stored UTC (naive), like the time clock and Jobber's visits."""
    try:
        from zoneinfo import ZoneInfo
        return when.replace(tzinfo=ZoneInfo("America/New_York")).astimezone(timezone.utc).replace(tzinfo=None)
    except Exception:  # noqa: BLE001
        return when


def local_day_window(first, last):
    """The UTC (start, end) that covers Pennsylvania days first..last."""
    return local_to_utc(datetime.combine(first, datetime.min.time())), local_to_utc(datetime.combine(last + timedelta(days=1), datetime.min.time()))


def clock_text(when):
    return when.strftime("%-I:%M %p")


def visit_when(visit):
    start = to_local(visit.start_at)
    end = to_local(visit.end_at) if visit.end_at else None
    return clock_text(start) + (f"–{clock_text(end)}" if end and end.date() == start.date() else "")


def schedule_events(first, last, user=None):
    """{day: [event]} for Pennsylvania days first..last: visits on the schedule (made here or from Jobber), site reviews,
    quote presentations and a job's run of work days (not for a job whose visits came from Jobber). user: only theirs."""
    events = {}
    def add(day, event):
        if first <= day <= last:
            events.setdefault(day, []).append(event)
    lo, hi = local_day_window(first, last)
    visits = JobScheduleVisit.query.filter(JobScheduleVisit.start_at >= lo, JobScheduleVisit.start_at < hi).order_by(JobScheduleVisit.start_at).all()
    jobber_jobs = {job_id for (job_id,) in db.session.query(JobScheduleVisit.job_id).filter(JobScheduleVisit.jobber_id != "").distinct()}
    for visit in visits:
        job = visit.job
        if job is None or (user is not None and user.id not in visit.user_ids and not (job.assigned_user_id == user.id and not visit.user_ids)):
            continue
        add(to_local(visit.start_at).date(), {"job": job, "type": "review" if "review" in (visit.title or "").lower() else "work",
                                              "label": visit.title or "Visit", "time": visit_when(visit) + (" · " + ", ".join(visit.people) if visit.people else ""),
                                              "visit_id": visit.id, "removable": not visit.jobber_id, "sort": visit.start_at})
    query = Job.query.filter(db.or_(Job.review_at.between(datetime.combine(first, datetime.min.time()), datetime.combine(last + timedelta(days=1), datetime.min.time())),
                                    Job.quote_presentation_at.between(datetime.combine(first, datetime.min.time()), datetime.combine(last + timedelta(days=1), datetime.min.time())),
                                    db.and_(Job.work_start_date.isnot(None), Job.work_start_date <= last, Job.work_start_date >= first - timedelta(days=SCHEDULE_MAX_DAYS * 3))))
    if user is not None:
        query = query.filter(Job.assigned_user_id == user.id)
    for job in query.all():
        if job.review_at:
            add(job.review_at.date(), {"job": job, "type": "review", "label": "Site review", "time": clock_text(job.review_at), "sort": job.review_at})
        if job.quote_presentation_at:
            add(job.quote_presentation_at.date(), {"job": job, "type": "quote", "label": "Read quote", "time": clock_text(job.quote_presentation_at), "sort": job.quote_presentation_at})
        if job.work_start_date and job.id not in jobber_jobs:
            days = max(job.duration_days or 1, 1)
            start_time = datetime.strptime(job.work_start_time, "%H:%M") if job.work_start_time else None
            for offset in range(days):
                work_date = job.work_start_date + timedelta(days=offset)
                add(work_date, {"job": job, "type": "work", "label": f"Work day {offset + 1}/{days}", "time": clock_text(start_time) if start_time else "",
                                "sort": datetime.combine(work_date, start_time.time() if start_time else datetime.min.time())})
    for day_events in events.values():
        day_events.sort(key=lambda e: (to_local(e["sort"]) if e.get("visit_id") else e["sort"]))
    return events


def scheduled_today(user, day=None):
    """The jobs on this person's schedule for the day (Pennsylvania), each once, earliest first: [{"job", "what", "time"}].
    Only open jobs. This is the list a person picks from to start a job visit on the time clock."""
    day = day or pa_today()
    found, seen = [], set()
    for event in schedule_events(day, day, user).get(day, []):
        job = event["job"]
        if job.id in seen or job.status in ("completed", "declined") or job.archived_at:
            continue
        seen.add(job.id)
        found.append({"job": job, "what": event["label"], "time": event["time"].split(" · ")[0]})
    return found


def can_schedule():
    return current_user.can("view_all_schedules")


@app.route("/schedule")
@login_required
def schedule():
    today = pa_today()
    try:
        anchor = date.fromisoformat(request.args.get("date", today.isoformat()))
    except ValueError:
        anchor = today
    view = request.args.get("view", "month")
    if view not in {"month", "week", "day"}: view = "month"
    first_day = anchor.replace(day=1)
    weeks = calendar.Calendar(firstweekday=6).monthdatescalendar(anchor.year, anchor.month)
    week_start = anchor - timedelta(days=(anchor.weekday() + 1) % 7)
    week_days = [week_start + timedelta(days=i) for i in range(7)]
    first, last = (weeks[0][0], weeks[-1][-1]) if view == "month" else (week_days[0], week_days[-1]) if view == "week" else (anchor, anchor)
    events = schedule_events(first, last, None if current_user.can("view_all_schedules") else current_user)
    jump = 1 if view == "day" else 7 if view == "week" else 31
    previous_date = (first_day - timedelta(days=1)) if view == "month" else anchor - timedelta(days=jump)
    next_date = (first_day.replace(day=28) + timedelta(days=4)).replace(day=1) if view == "month" else anchor + timedelta(days=jump)
    crew = User.query.order_by(User.username).all() if can_schedule() else []
    return render_template("schedule.html", weeks=weeks, week_days=week_days, events=events, current_month=first_day, anchor=anchor, previous_date=previous_date,
                           next_date=next_date, today=today, view=view, crew=crew, schedule_what=SCHEDULE_WHAT, may_schedule=can_schedule())


@app.route("/schedule/jobs.json")
@login_required
def schedule_jobs():
    """Open jobs to put on the schedule: what was typed (number, title, client), or those waiting to be scheduled."""
    if not can_schedule():
        abort(403)
    words = request.args.get("q", "").split()[:5]
    query = Job.query.join(Client).filter(*OPEN_JOB).options(db.noload(Job.schedule_visits), db.defer(Job.jobber_raw))
    for word in words:
        like = f"%{word}%"
        terms = [Job.title.ilike(like), Client.first_name.ilike(like), Client.last_name.ilike(like), Client.company_name.ilike(like), Job.address_line1.ilike(like)]
        if word.lstrip("#").isdigit():
            terms.append(Job.job_number == int(word.lstrip("#")))
        query = query.filter(db.or_(*terms))
    if not words:
        waiting = db.case((Job.status == "approved", 0), (Job.work_start_date.is_(None), 1), else_=2)
        query = query.order_by(waiting, Job.updated_at.desc())
    else:
        query = query.order_by(Job.updated_at.desc())
    found = query.limit(12).all()
    counts = materials_counts([j.id for j in found])
    rows = []
    for j in found:
        state = materials_words(counts.get(j.id))
        rows.append({"id": j.id, "number": j.job_number, "title": j.title, "client": j.client.full_name if j.client else "", "address": j.job_address,
                     "status": JOB_STATUS_LABELS.get(j.status, j.status), "assigned": j.assigned_user_id or "",
                     "materials_ready": state["ready"], "materials": state["words"]})
    return jsonify({"jobs": rows})


def parse_clock(value, default):
    value = (value or "").strip() or default
    if not re.fullmatch(r"([01]?\d|2[0-3]):[0-5]\d", value):
        raise ValueError
    return datetime.strptime(value, "%H:%M").time()


@app.route("/schedule/assign", methods=["POST"])
@login_required
def schedule_assign():
    """Put a job on the schedule from the calendar: a day (and the working days after it), a time, who goes. One visit a day."""
    check_csrf()
    if not can_schedule():
        abort(403)
    job = db.session.get(Job, request.form.get("job_id", type=int) or 0)
    back = url_for("schedule", view=request.form.get("view", "month"), date=request.form.get("date", ""))
    try:
        day = date.fromisoformat(request.form.get("date", ""))
        start, end = parse_clock(request.form.get("start"), "07:30"), parse_clock(request.form.get("end"), "16:00")
        days = int(request.form.get("days", "1") or 1)
    except ValueError:
        flash("Pick a day and times like 7:30 AM.", "error")
        return redirect(back)
    people = [u for u in (db.session.get(User, int(v)) for v in request.form.getlist("user_ids") if str(v).isdigit()) if u]
    what = " ".join(request.form.get("what", "").split())[:80] or "Work"
    if job is None or job.archived_at or job.status in ("completed", "declined"):
        flash("Pick an open job to schedule.", "error"); return redirect(back)
    if not people:
        flash("Pick who's going.", "error"); return redirect(back)
    if end <= start:
        flash("The end time must be after the start time.", "error"); return redirect(back)
    if what == "Work":                                      # 1.69.0: "Cant schedule until all materials arrive"
        state = job_materials(job)
        if not state["ready"] and request.form.get("materials_override") != "1":
            flash(f'#{job.job_number} is waiting on materials ({state["words"]}). Tick "Schedule anyway" to put the work on the calendar before they arrive.', "error")
            return redirect(back)
    days = min(max(days, 1), SCHEDULE_MAX_DAYS)
    weekend_start = day.weekday() >= 5
    dates, current = [], day
    while len(dates) < days:
        if weekend_start or current.weekday() < 5:          # a run of days skips the weekend unless it starts on one
            dates.append(current)
        current += timedelta(days=1)
    for n, when in enumerate(dates, 1):
        db.session.add(JobScheduleVisit(job=job, title=what + (f" · day {n}/{len(dates)}" if len(dates) > 1 else ""),
                                        start_at=local_to_utc(datetime.combine(when, start)), end_at=local_to_utc(datetime.combine(when, end)),
                                        people_json=json.dumps([p.username for p in people]), user_ids_json=json.dumps([p.id for p in people])))
    if job.assigned_user_id is None:
        job.assigned_user = people[0]
    if job.status == "approved" and what == "Work":
        job.status = "scheduled"
    db.session.commit()
    names = ", ".join(p.username for p in people)
    flash(f'Scheduled #{job.job_number} "{job.title}" for {names}: {dates[0].strftime("%a %b %-d")}'
          + (f" – {dates[-1].strftime('%a %b %-d')} ({len(dates)} days)" if len(dates) > 1 else "") + f", {clock_text(datetime.combine(day, start))}.", "success")
    return redirect(back)


@app.route("/schedule/visits/<int:visit_id>/remove", methods=["POST"])
@login_required
def remove_schedule_visit(visit_id):
    """Take a visit made here off the schedule (Jobber's own visits stay: they come from Jobber)."""
    check_csrf()
    if not can_schedule():
        abort(403)
    visit = db.get_or_404(JobScheduleVisit, visit_id)
    back = url_for("schedule", view=request.form.get("view", "month"), date=request.form.get("date", ""))
    if visit.jobber_id:
        flash("That visit comes from Jobber; change it there.", "error")
        return redirect(back)
    job = visit.job
    db.session.delete(visit)
    db.session.commit()
    flash(f'Took "{visit.title}" for #{job.job_number} off the schedule.', "success")
    return redirect(back)


# ---------------- Time tracking ----------------

@app.route("/time-tracking")
@login_required
def time_tracking():
    active_clock = ClockSession.query.filter_by(user_id=current_user.id, clock_out=None).order_by(ClockSession.clock_in.desc()).first()
    active_visit = None
    if active_clock:
        active_visit = JobVisit.query.filter_by(clock_session_id=active_clock.id, ended_at=None).first()
    recent = ClockSession.query.filter_by(user_id=current_user.id).order_by(ClockSession.clock_in.desc()).limit(14).all()
    return_job = return_day_job(request.args.get("return_day", type=int))
    return render_template("time_tracking.html", active_clock=active_clock, active_visit=active_visit, today_jobs=scheduled_today(current_user), return_job=return_job,
                           today=pa_today(), sessions=recent, now=datetime.utcnow())


@app.route("/time-tracking/clock-in", methods=["POST"])
@login_required
def clock_in():
    check_csrf()
    if ClockSession.query.filter_by(user_id=current_user.id, clock_out=None).first():
        flash("You are already clocked in.", "error")
    else:
        db.session.add(ClockSession(user=current_user, notes=request.form.get("notes", "").strip()))
        db.session.commit()
        flash("Clocked in.", "success")
    return redirect(url_for("time_tracking"))


@app.route("/time-tracking/clock-out", methods=["POST"])
@login_required
def clock_out():
    check_csrf()
    clock = ClockSession.query.filter_by(user_id=current_user.id, clock_out=None).first()
    if not clock:
        flash("You are not clocked in.", "error")
    else:
        now = datetime.utcnow()
        for visit in clock.visits:
            if visit.ended_at is None:
                visit.ended_at = now
        clock.clock_out = now
        db.session.commit()
        flash("Clocked out. Any active job visit was stopped too.", "success")
    return redirect(url_for("time_tracking"))


@app.route("/time-tracking/start-visit", methods=["POST"])
@login_required
def start_job_visit():
    check_csrf()
    clock = ClockSession.query.filter_by(user_id=current_user.id, clock_out=None).first()
    if not clock:
        flash("Clock in before starting a job visit.", "error")
    elif JobVisit.query.filter_by(clock_session_id=clock.id, ended_at=None).first():
        flash("Stop the current job visit before starting another.", "error")
    else:
        job_id = request.form.get("job_id", type=int)
        job = next((row["job"] for row in scheduled_today(current_user) if row["job"].id == job_id), None)
        if not job:
            flash("You can start a visit only on a job on your schedule today. Ask the office to put it on your schedule.", "error")
        else:
            db.session.add(JobVisit(clock_session=clock, job=job, notes=request.form.get("notes", "").strip(), hourly_rate=current_user.hourly_rate or 0))
            db.session.commit()
            flash(f'Started visit for "{job.title}".', "success")
    return redirect(url_for("time_tracking"))


@app.route("/time-tracking/stop-visit", methods=["POST"])
@login_required
def stop_job_visit():
    check_csrf()
    clock = ClockSession.query.filter_by(user_id=current_user.id, clock_out=None).first()
    visit = JobVisit.query.filter_by(clock_session_id=clock.id, ended_at=None).first() if clock else None
    if not visit:
        flash("No job visit is running.", "error")
    else:
        visit.ended_at = datetime.utcnow()
        job = visit.job
        assessed = job is not None and job.status in ASSESSMENT_STATUSES and job.archived_at is None
        if assessed:
            job.status = "working_quote"          # the assessment is done: it needs a quote (Pipeline, 1.68.0)
        db.session.commit()
        if assessed:
            flash("Assessment done. Set the day you're going back with the quote.", "success")
            return redirect(url_for("time_tracking", return_day=job.id) + "#return-day")
        flash("Job visit stopped. General paid time continues until you clock out.", "success")
    return redirect(url_for("time_tracking"))


ASSESSMENT_STATUSES = ("new_request", "review_scheduled")


def return_day_job(job_id):
    """The job whose quote return day this person may set: one they had a visit on, still before a quote is presented."""
    job = db.session.get(Job, job_id) if job_id else None
    if job is None or job.archived_at is not None or job.status not in ("working_quote", "quote_scheduled"):
        return None
    mine = (JobVisit.query.join(ClockSession, JobVisit.clock_session_id == ClockSession.id)
            .filter(JobVisit.job_id == job.id, ClockSession.user_id == current_user.id).first())
    return job if mine or current_user.can("view_jobs") else None


@app.route("/time-tracking/return-day/<int:job_id>", methods=["POST"])
@login_required
def quote_return_day(job_id):
    """After the assessment, the electrician books the visit to go back with the quote (Job.quote_presentation_at)."""
    check_csrf()
    job = return_day_job(job_id)
    if job is None:
        abort(404)
    when, error = parse_optional_datetime(request.form.get("when", ""), "The return day")
    if error or when is None:
        flash(error or "Pick the day and time you're going back.", "error")
        return redirect(url_for("time_tracking", return_day=job.id) + "#return-day")
    job.quote_presentation_at = when
    db.session.commit()
    flash(f"Going back to {job.client.full_name if job.client else 'the client'} with the quote on {when.strftime('%A, %B %-d at %-I:%M %p')}.", "success")
    return redirect(url_for("time_tracking"))


@app.route("/time-tracking/timesheet")
@login_required
def timesheet():
    period_value = request.args.get("period", "")
    try:
        start = date.fromisoformat(period_value)
    except ValueError:
        anchor_start = date(2026, 8, 13)
        cycles = (date.today() - anchor_start).days // 14
        start = anchor_start + timedelta(days=cycles * 14)
    end = start + timedelta(days=14)
    selected_user_id = (request.args.get("user_id", type=int) or current_user.id) if current_user.can("view_all_timesheets") else current_user.id
    sessions = ClockSession.query.filter(ClockSession.user_id == selected_user_id, ClockSession.clock_in >= datetime.combine(start, datetime.min.time()), ClockSession.clock_in < datetime.combine(end, datetime.min.time())).order_by(ClockSession.clock_in).all()
    users = User.query.order_by(User.username).all() if current_user.can("view_all_timesheets") else [current_user]
    return render_template("timesheet.html", sessions=sessions, start=start, end=end, period_end=end-timedelta(days=1), previous=start-timedelta(days=14), next_period=start+timedelta(days=14), selected_user_id=selected_user_id, users=users)


# ---------------- Bookkeeping tasks ----------------

@app.route("/bookkeeping/tasks")
@login_required
def tasks():
    task_list = WorkTask.query.order_by(WorkTask.due_date.is_(None), WorkTask.due_date, WorkTask.created_at.desc()).all()
    columns = {status: [task for task in task_list if task.status == status] for status in TASK_STATUSES}
    messages = TaskAgentMessage.query.filter_by(user_id=current_user.id).order_by(TaskAgentMessage.created_at.desc()).limit(30).all()[::-1]
    return render_template("tasks.html", columns=columns, status_labels=TASK_STATUSES, users=User.query.order_by(User.username).all(), messages=messages, api_ready=bool(os.environ.get("OPENAI_API_KEY")))


@app.route("/bookkeeping/tasks/brendon", methods=["POST"])
@login_required
def ask_brendon():
    check_csrf()
    message = request.form.get("message", "").strip()
    if not message:
        flash("Tell Brendon what needs done or what was completed.", "error")
        return redirect(url_for("tasks"))
    db.session.add(TaskAgentMessage(user=current_user, role="user", content=message)); db.session.commit()
    try:
        result = build_brendon_response(message)
        action_results = apply_brendon_actions(result.get("actions", []))
        response_text = result.get("message", "").strip() or "I reviewed the task list."
        if action_results:
            response_text += "\n\n" + "\n".join(f"• {item}" for item in action_results)
    except Exception:
        app.logger.exception("Brendon task assistant failed")
        response_text = "I could not update tasking just now. Check the API key and error log, then try again."
    db.session.add(TaskAgentMessage(user=current_user, role="assistant", content=response_text)); db.session.commit()
    return redirect(url_for("tasks"))


@app.route("/bookkeeping/tasks/new", methods=["POST"])
@login_required
def create_task():
    check_csrf()
    title = request.form.get("title", "").strip()
    if not title:
        flash("Task title is required.", "error")
        return redirect(url_for("tasks"))
    task = WorkTask(title=title, description=request.form.get("description", "").strip(), category=request.form.get("category", "").strip() or "General", priority=request.form.get("priority", "normal"), created_by=current_user)
    assigned_id = request.form.get("assigned_user_id", "")
    task.assigned_user = db.session.get(User, int(assigned_id)) if assigned_id.isdigit() else None
    due = request.form.get("due_date", "")
    task.due_date = date.fromisoformat(due) if due else None
    db.session.add(task); db.session.commit()
    flash("Task created.", "success")
    return redirect(url_for("tasks"))


@app.route("/bookkeeping/tasks/<int:task_id>/status", methods=["POST"])
@login_required
def update_task_status(task_id):
    check_csrf()
    task = db.get_or_404(WorkTask, task_id)
    status = request.form.get("status", "")
    if status in TASK_STATUSES:
        task.status = status
        task.completed_at = datetime.utcnow() if status == "completed" else None
        db.session.commit()
    return redirect(url_for("tasks"))


@app.route("/bookkeeping/tasks/<int:task_id>/delete", methods=["POST"])
@login_required
def delete_task(task_id):
    check_csrf(); db.session.delete(db.get_or_404(WorkTask, task_id)); db.session.commit()
    flash("Task deleted.", "success")
    return redirect(url_for("tasks"))


# ---------------- Training and Darwin ----------------

@app.route("/bookkeeping/training")
@login_required
def trainings():
    return render_template("trainings.html", trainings=Training.query.order_by(Training.training_date.desc(), Training.created_at.desc()).all())


@app.route("/bookkeeping/training/new", methods=["GET", "POST"])
@login_required
def create_training():
    if request.method == "POST":
        check_csrf()
        title = request.form.get("title", "").strip()
        if not title:
            flash("Training title is required.", "error")
            return render_template("training_form.html", training=None, form=request.form), 400
        training = Training(title=title, provider=request.form.get("provider", "").strip(), category=request.form.get("category", "").strip() or "General", attendees=request.form.get("attendees", "").strip(), description=request.form.get("description", "").strip(), notes=request.form.get("notes", "").strip(), created_by=current_user)
        date_value = request.form.get("training_date", "")
        training.training_date = date.fromisoformat(date_value) if date_value else None
        db.session.add(training); db.session.commit()
        flash("Training record created.", "success")
        return redirect(url_for("training_detail", training_id=training.id))
    return render_template("training_form.html", training=None, form={})


@app.route("/bookkeeping/training/<int:training_id>")
@login_required
def training_detail(training_id):
    return render_template("training_detail.html", training=db.get_or_404(Training, training_id), api_ready=bool(os.environ.get("OPENAI_API_KEY")))


@app.route("/bookkeeping/training/<int:training_id>/edit", methods=["GET", "POST"])
@login_required
def edit_training(training_id):
    training = db.get_or_404(Training, training_id)
    if request.method == "POST":
        check_csrf()
        title = request.form.get("title", "").strip()
        if not title:
            flash("Training title is required.", "error")
            return render_template("training_form.html", training=training, form=request.form), 400
        training.title = title
        training.provider = request.form.get("provider", "").strip()
        training.category = request.form.get("category", "").strip() or "General"
        training.attendees = request.form.get("attendees", "").strip()
        training.description = request.form.get("description", "").strip()
        training.notes = request.form.get("notes", "").strip()
        date_value = request.form.get("training_date", "")
        try: training.training_date = date.fromisoformat(date_value) if date_value else None
        except ValueError:
            flash("Enter a valid training date.", "error")
            return render_template("training_form.html", training=training, form=request.form), 400
        db.session.commit(); flash("Training updated.", "success")
        return redirect(url_for("training_detail", training_id=training.id))
    return render_template("training_form.html", training=training, form={})


@app.route("/bookkeeping/training/<int:training_id>/files", methods=["POST"])
@login_required
def upload_training_files(training_id):
    check_csrf(); training = db.get_or_404(Training, training_id)
    uploads = [file for file in request.files.getlist("files") if file and file.filename]
    upload_dir = os.path.join(basedir, "static", "uploads", "training", str(training.id)); os.makedirs(upload_dir, exist_ok=True)
    allowed = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf", ".txt", ".md", ".csv"}
    added = 0
    for upload in uploads:
        extension = os.path.splitext(upload.filename)[1].lower()
        if extension not in allowed: continue
        stored = f"{secrets.token_hex(8)}-{secure_filename(upload.filename)}"; path = os.path.join(upload_dir, stored); upload.save(path)
        extracted = ""
        if extension in {".pdf", ".txt", ".md", ".csv"}:
            try: extracted = extract_reference_text(path, extension)
            except Exception: app.logger.exception("Training file extraction failed")
        db.session.add(TrainingFile(training=training, original_name=upload.filename, stored_name=stored, mime_type=upload.mimetype or "", extracted_text=extracted)); added += 1
    db.session.commit(); flash(f"Uploaded {added} training file(s).", "success")
    return redirect(url_for("training_detail", training_id=training.id))


@app.route("/bookkeeping/training-files/<int:file_id>")
@login_required
def training_file(file_id):
    reference = db.get_or_404(TrainingFile, file_id)
    directory = os.path.join(basedir, "static", "uploads", "training", str(reference.training_id))
    return send_from_directory(directory, reference.stored_name, as_attachment=request.args.get("download") == "1")


@app.route("/bookkeeping/training/<int:training_id>/summarize", methods=["POST"])
@login_required
def summarize_training(training_id):
    check_csrf(); training = db.get_or_404(Training, training_id)
    try:
        training.ai_summary = ask_darwin(training, "Create a concise training summary with key lessons, safety points, and practical field takeaways.")
        db.session.commit(); flash("Darwin updated the training summary.", "success")
    except Exception:
        app.logger.exception("Darwin summary failed"); flash("Darwin could not create the summary. Check the API key and error log.", "error")
    return redirect(url_for("training_detail", training_id=training.id))


@app.route("/bookkeeping/training/<int:training_id>/ask", methods=["POST"])
@login_required
def ask_training(training_id):
    check_csrf(); training = db.get_or_404(Training, training_id); question = request.form.get("question", "").strip()
    if question:
        training.messages.append(TrainingMessage(role="user", content=question))
        try: training.messages.append(TrainingMessage(role="assistant", content=ask_darwin(training, question)))
        except Exception: app.logger.exception("Darwin Q&A failed"); training.messages.append(TrainingMessage(role="assistant", content="I could not answer just now. Check the API key and error log, then try again."))
        db.session.commit()
    return redirect(url_for("training_detail", training_id=training.id))


@app.route("/settings", methods=["GET"])
@login_required
def settings():
    return render_settings_page()


@app.route("/settings/quote-tax", methods=["POST"])
@login_required
def update_quote_tax():
    """Settings -> Quote pricing: the tax % folded into every price a client sees (quotes already confirmed keep theirs)."""
    check_csrf()
    rate = _num(request.form.get("quote_tax_rate"))
    if rate is None or rate > 20:
        flash("Type a tax rate from 0 to 20 %.", "error")
    else:
        set_company_setting("quote_tax_rate", round(rate, 3))
        flash(f"Client prices on new quotes now include {rate:g}% tax (quotes already confirmed keep theirs).", "success")
    return redirect(url_for("settings") + "#quote-pricing")


@app.route("/settings/ai-model", methods=["POST"])
@login_required
def update_quote_model():
    """Settings -> AI models: which model builds quotes ('' = the server's or the default)."""
    check_csrf()
    model = re.sub(r"[^A-Za-z0-9._:-]", "", request.form.get("quote_model", ""))[:80]
    set_company_setting("quote_model", model)
    flash(f"Quotes are now built with {model}." if model else f"Quotes use {quote_model_choice()[0]} ({quote_model_choice()[1]}).", "success")
    return redirect(url_for("settings") + "#ai-models")


@app.route("/settings/routing", methods=["POST"])
@login_required
def update_routing_settings():
    check_csrf(); address = request.form.get("dispatch_address", "").strip()
    if not address:
        flash("A dispatch address is required.", "error")
    else:
        try:
            road_factor = float(request.form.get("travel_road_factor", "1.25"))
            average_speed = float(request.form.get("travel_average_speed", "45"))
            if not 1 <= road_factor <= 3 or not 10 <= average_speed <= 80:
                raise ValueError
        except ValueError:
            flash("Road factor must be 1–3 and average speed must be 10–80 mph.", "error")
            return redirect(url_for("settings"))
        set_company_setting("dispatch_address", address)
        set_company_setting("travel_road_factor", road_factor)
        set_company_setting("travel_average_speed", average_speed)
        Job.query.update({"drive_minutes":None, "drive_distance_miles":None, "drive_checked_at":None, "drive_error":""})
        db.session.commit()
        flash("Free travel-estimation settings saved. Automatic job estimates will be recalculated for future quotes.", "success")
    return redirect(url_for("settings"))


TOOL_TYPES = ["Hand Tool", "Power Tool", "Test Equipment", "Access Equipment", "Safety Equipment", "Vehicle / Trailer", "Rental", "Other"]


@app.route("/settings/tools")
@login_required
def tools_library():
    return render_template("tools_library.html", tools=ToolCatalog.query.filter_by(active=True).order_by(ToolCatalog.tool_type, ToolCatalog.name).all(), tool_types=TOOL_TYPES)


def populate_tool_from_form(tool):
    name = request.form.get("name", "").strip()
    tool_type = request.form.get("tool_type", "Other").strip()
    if not name:
        return "Tool name is required."
    duplicate = ToolCatalog.query.filter(ToolCatalog.lookup_key == normalize_item_name(name), ToolCatalog.id != tool.id).first()
    if duplicate and duplicate.active:
        return f'A tool named "{duplicate.name}" already exists.'
    try:
        rental_cost = max(float(request.form.get("rental_cost", "0") or 0), 0)
    except ValueError:
        return "Rental cost must be a number."
    tool.name = name
    tool.lookup_key = normalize_item_name(name)
    tool.tool_type = tool_type if tool_type in TOOL_TYPES else "Other"
    tool.rental_cost = rental_cost if tool.tool_type == "Rental" else 0
    tool.notes = request.form.get("notes", "").strip()
    tool.active = True
    return None


@app.route("/settings/tools/new", methods=["POST"])
@login_required
def create_tool():
    check_csrf()
    requested_name = request.form.get("name", "").strip()
    tool = ToolCatalog.query.filter_by(lookup_key=normalize_item_name(requested_name), active=False).first() or ToolCatalog()
    error = populate_tool_from_form(tool)
    if error:
        flash(error, "error")
    else:
        db.session.add(tool)
        db.session.commit()
        flash(f'Added "{tool.name}" to the Tools library.', "success")
    return redirect(url_for("tools_library"))


@app.route("/settings/tools/<int:tool_id>/edit", methods=["POST"])
@login_required
def edit_tool(tool_id):
    check_csrf()
    tool = db.get_or_404(ToolCatalog, tool_id)
    error = populate_tool_from_form(tool)
    if error:
        db.session.rollback()
        flash(error, "error")
    else:
        db.session.commit()
        flash(f'Updated "{tool.name}" everywhere it is used.', "success")
    return redirect(url_for("tools_library"))


@app.route("/settings/tools/<int:tool_id>/delete", methods=["POST"])
@login_required
def delete_tool(tool_id):
    check_csrf()
    tool = db.get_or_404(ToolCatalog, tool_id)
    tool.active = False
    db.session.commit()
    flash(f'Removed "{tool.name}" from the available Tools list. Existing Services keep their reference.', "success")
    return redirect(url_for("tools_library"))


@app.route("/settings/bug-reports")
@login_required
def settings_bug_reports():
    selected_status = request.args.get("status", "active")
    query = BugReport.query
    if selected_status == "active":
        query = query.filter(BugReport.status.in_(["open", "in_progress"]))
    elif selected_status in BUG_STATUSES:
        query = query.filter_by(status=selected_status)
    reports = query.order_by(
        db.case((BugReport.priority == "critical", 0), (BugReport.priority == "high", 1), (BugReport.priority == "normal", 2), else_=3),
        BugReport.created_at.desc(),
    ).all()
    counts = {status: BugReport.query.filter_by(status=status).count() for status in BUG_STATUSES}
    return render_template("bug_reports.html", reports=reports, selected_status=selected_status, counts=counts, bug_statuses=BUG_STATUSES, bug_priorities=BUG_PRIORITIES,
                           server_errors=server_errors(), slow_pages=slow_pages(), slow_seconds=SLOW_SECONDS)


@app.route("/settings/bug-reports/new", methods=["POST"])
@login_required
def create_bug_report():
    check_csrf()
    title = request.form.get("title", "").strip()
    description = request.form.get("description", "").strip()
    if not title or not description:
        flash("A bug title and description are required.", "error")
        return redirect(url_for("settings_bug_reports"))
    priority = request.form.get("priority", "normal")
    report = BugReport(
        title=title,
        description=description,
        area=request.form.get("area", "").strip() or "General",
        page_url=request.form.get("page_url", "").strip(),
        priority=priority if priority in BUG_PRIORITIES else "normal",
        created_by=current_user,
    )
    db.session.add(report)
    db.session.commit()
    flash(f'Bug #{report.id} reported.', "success")
    return redirect(url_for("settings_bug_reports", status="active") + f"#bug-{report.id}")


@app.route("/settings/bug-reports/<int:bug_id>", methods=["POST"])
@login_required
def update_bug_report(bug_id):
    check_csrf()
    report = db.get_or_404(BugReport, bug_id)
    status = request.form.get("status", report.status)
    priority = request.form.get("priority", report.priority)
    if status not in BUG_STATUSES or priority not in BUG_PRIORITIES:
        abort(400)
    report.status = status
    report.priority = priority
    report.resolution_notes = request.form.get("resolution_notes", "").strip()
    report.completed_at = datetime.utcnow() if status == "completed" else None
    db.session.commit()
    flash(f'Bug #{report.id} marked {BUG_STATUSES[status].lower()}.', "success")
    return redirect(url_for("settings_bug_reports", status=request.form.get("return_status", "active")) + f"#bug-{report.id}")


def render_settings_page(new_local_cooper_token=None):
    users = User.query.order_by(User.username).all()
    agents = AiAgent.query.order_by(AiAgent.name).all()
    token_setting = db.session.get(CompanySetting, LOCAL_COOPER_TOKEN_KEY)
    return render_template(
        "settings.html",
        users=users,
        agents=agents,
        roles=list(two_roles()),
        local_cooper_token_active=token_setting is not None,
        new_local_cooper_token=new_local_cooper_token,
        jobber_connected=jobber_connected(), qb_connected=qb_ready(), jobber_state=jobber_pull_state(), jobber_last_import=jobber_json("last_import"),
        listener_latest=listener_latest_version(), listener_running=(db.session.get(CompanySetting, "cooper_listener_version").value if db.session.get(CompanySetting, "cooper_listener_version") else ""),
        dispatch_address=get_dispatch_address(),
        travel_road_factor=get_numeric_setting("travel_road_factor", 1.25),
        travel_average_speed=get_numeric_setting("travel_average_speed", 45),
        quote_tax=quote_tax_rate(),
        quote_model=quote_model_choice(), quote_model_used=json.loads((db.session.get(CompanySetting, "quote_model_used") or CompanySetting(value="{}")).value or "{}"),
        fallback_model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"), ai_connected=bool(OpenAI is not None and os.environ.get("OPENAI_API_KEY")),
        account_models=account_models() if request.args.get("models") or request.args.get("ai") else [],
        billing_view=billing_settings_view(),
    )


@app.route("/settings/local-cooper-token/generate", methods=["POST"])
@login_required
def generate_local_cooper_token():
    check_csrf()
    token = secrets.token_urlsafe(36)
    setting = db.session.get(CompanySetting, LOCAL_COOPER_TOKEN_KEY) or CompanySetting(key=LOCAL_COOPER_TOKEN_KEY)
    setting.value = generate_password_hash(token)
    db.session.add(setting)
    db.session.commit()
    flash("Local Cooper Updater token generated. Copy it now; it will not be shown again.", "success")
    return render_settings_page(new_local_cooper_token=token)


@app.route("/settings/local-cooper-token/revoke", methods=["POST"])
@login_required
def revoke_local_cooper_token():
    check_csrf()
    setting = db.session.get(CompanySetting, LOCAL_COOPER_TOKEN_KEY)
    if setting:
        db.session.delete(setting)
        db.session.commit()
    flash("Local Cooper Updater access revoked.", "success")
    return redirect(url_for("settings"))


@app.route("/api/local-cooper/items", methods=["GET"])
@local_cooper_api_required
def local_cooper_items():
    items = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.cooper_part_number != "").order_by(PriceItem.name).all()
    return jsonify({
        "items": [{
            "id": item.id,
            "name": item.name,
            "part_number": item.cooper_part_number.strip(),
            "unit": item.unit,
            "current_price": item.price,
        } for item in items]
    })


PICTURE_RETRY = timedelta(days=7)


def ask_cooper_for_pictures(items):
    """Pricing Sheet items a page is showing with no picture (and a Cooper part number) are sent to the office listener by
    themselves: one queued "pictures" run collects them (a page's items are added to it while it waits); an item is asked
    for once a week at most; a picture someone uploaded is never replaced. Returns the run's status address to watch, or ''."""
    now = datetime.utcnow()
    want = {item.id: item for item in items if item is not None and item.active and (item.cooper_part_number or "").strip()
            and not item.image_path and item.image_source != "upload" and (item.picture_asked_at is None or item.picture_asked_at < now - PICTURE_RETRY)}
    expire_stale_cooper_runs()
    active = PriceSyncRun.query.filter(PriceSyncRun.status.in_(("queued", "running"))).order_by(PriceSyncRun.id.desc()).first()
    if not want:
        return url_for("cooper_sync_status", batch_id=active.batch_id) if active and active.mode == "pictures" else ""
    if active is not None and not (active.mode == "pictures" and active.status == "queued"):
        return ""                                       # the listener is busy with something else: asked again on a later page
    if active is not None:
        run = active
        ids = sorted(set(run.item_ids) | set(want))
        run.item_ids_json = json.dumps(ids); run.total = len(ids)
    else:
        batch = PriceSyncBatch(supplier="cooper", created_by_user_id=current_user.id if current_user.is_authenticated else None)
        db.session.add(batch); db.session.flush()
        run = PriceSyncRun(batch=batch, mode="pictures", total=len(want), item_ids_json=json.dumps(sorted(want)),
                           activity_log=json.dumps(["Pictures asked for by themselves for items shown without one; their prices come back "
                                                    "for review too. Waiting for the office listener."]))
        db.session.add(run)
    for item in want.values():
        item.picture_asked_at = now
    db.session.commit()
    return url_for("cooper_sync_status", batch_id=run.batch_id)


def expire_stale_cooper_runs():
    cutoff = datetime.utcnow() - timedelta(minutes=30)
    stale = PriceSyncRun.query.filter(PriceSyncRun.status.in_(("queued", "running")), PriceSyncRun.updated_at < cutoff).all()
    for run in stale:
        run.status = "failed"
        run.error_message = "The office Cooper listener stopped responding for more than 30 minutes."
        append_sync_log(run, run.error_message)
    unanswered = PriceSyncRun.query.filter(PriceSyncRun.mode == "search", PriceSyncRun.status == "queued",      # a search nobody picked up
                                           PriceSyncRun.updated_at < datetime.utcnow() - timedelta(minutes=10)).all()
    for run in unanswered:                                       # never holds the queue for other Cooper jobs
        run.status = "failed"
        run.error_message = "Nobody picked up the Cooper search: the office listener wasn't running."
        append_sync_log(run, run.error_message)
    stale += unanswered
    if stale:
        db.session.commit()


def store_local_cooper_results(submitted, batch=None):
    if batch is None:
        batch = PriceSyncBatch(supplier="cooper", created_by_user_id=None)
        db.session.add(batch); db.session.flush()
        run = PriceSyncRun(batch=batch)
        db.session.add(run)
    else:
        run = batch.run
        for row in list(batch.rows):
            db.session.delete(row)
    run.status = "complete"; run.current = len(submitted); run.total = len(submitted); run.error_message = ""
    append_sync_log(run, "Price check complete. Review the proposed prices before applying changes.")
    matched_count = error_count = 0
    seen_item_ids = set()
    for result in submitted:
        item_id = result.get("item_id") if isinstance(result, dict) else None
        item = db.session.get(PriceItem, item_id) if isinstance(item_id, int) else None
        if item is None or item_id in seen_item_ids:
            error_count += 1; continue
        seen_item_ids.add(item_id)
        row = PriceSyncRow(batch=batch, price_item=item, part_number=item.cooper_part_number.strip(), old_price=item.price, matched_name=str(result.get("name") or "")[:255])
        submitted_part = " ".join(str(result.get("part_number") or "").casefold().split())
        expected_part = " ".join(item.cooper_part_number.casefold().split())
        if result.get("status") == "error":
            row.status = "error"; row.message = str(result.get("error") or "Local scanner could not read this item.")[:255]; error_count += 1
        elif submitted_part != expected_part:
            row.status = "error"; row.message = "Returned part number did not exactly match the Pricing Sheet."; error_count += 1
        else:
            try:
                row.new_price, row.message = calculate_local_cooper_price(item, result.get("source_price"), result.get("source_quantity", 1), result.get("source_unit"))
                row.status = "matched"; matched_count += 1
            except ValueError as exc:
                row.status = "error"; row.message = str(exc)[:255]; error_count += 1
        db.session.add(row)
    db.session.commit()
    return batch, matched_count, error_count


@app.route("/api/local-cooper/commands/next", methods=["GET"])
@local_cooper_api_required
def local_cooper_next_command():
    expire_stale_cooper_runs()
    running = PriceSyncRun.query.filter_by(status="running").order_by(PriceSyncRun.updated_at.desc()).first()
    if running:
        return jsonify({"command": None, "state": "busy", "batch_id": running.batch_id})
    run = PriceSyncRun.query.filter_by(status="queued").order_by(PriceSyncRun.mode != "search", PriceSyncRun.id).first()   # a person waiting on a search goes first
    if run is None:
        return jsonify({"command": None, "state": "idle"})
    run.status = "running"; run.current = 0
    append_sync_log(run, "Office listener accepted the command and is opening Cooper.")
    db.session.commit()
    item_query = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.cooper_part_number != "")
    if run.only_zero_prices:
        item_query = item_query.filter(PriceItem.price <= 0)
    if run.mode == "cart":
        version = re.search(r"Updater/([\d.]+)", request.headers.get("User-Agent", ""))
        put_listener_version(version.group(1) if version else "1")
        order, data = cart_order_for(run)
        if not version or tuple(int(x) for x in version.group(1).split(".")[:2]) < (2, 9):
            run.status = "failed"; run.error_message = "This listener cannot fill a Cooper cart yet: download v2.9 or newer from Settings."
            append_sync_log(run, run.error_message)
            if order:
                order.cart_status = "failed"; order.cart_message = run.error_message
            db.session.commit()
            return jsonify({"command": None, "state": "idle"})
        if order:
            order.cart_status = "running"; db.session.commit()
        return jsonify({"state": "running", "command": {"id": run.batch_id, "mode": "cart", "cart_name": data.get("cart_name"), "items": data.get("items") or []}})
    if run.mode == "search":
        version = re.search(r"Updater/([\d.]+)", request.headers.get("User-Agent", ""))
        put_listener_version(version.group(1) if version else "1")
        if not version or tuple(int(x) for x in version.group(1).split(".")[:2]) < COOPER_SEARCH_VERSION:
            run.status = "failed"
            run.error_message = "The office listener is too old to search Cooper: download v%d.%d or newer from Settings → Local Cooper Updater." % COOPER_SEARCH_VERSION
            append_sync_log(run, run.error_message); db.session.commit()
            return jsonify({"command": None, "state": "idle"})
        return jsonify({"state": "running", "command": {"id": run.batch_id, "mode": "search", "q": cooper_search_state(run).get("q", ""),
                                                         "limit": COOPER_SEARCH_MAX, "items": []}})
    if run.mode == "catalog":
        version = re.search(r"Updater/([\d.]+)", request.headers.get("User-Agent", ""))
        put_listener_version(version.group(1) if version else "1")
        if not version or tuple(int(x) for x in version.group(1).split(".")[:2]) < (2, 1):
            run.status = "failed"; run.error_message = "This listener is too old to read Cooper's catalog: download v2.1 or newer from Settings."
            append_sync_log(run, run.error_message); db.session.commit()
            return jsonify({"command": None, "state": "idle"})
        return jsonify({"state": "running", "command": {"id": run.batch_id, "mode": "catalog", "items": [], "limit": run.limit_items,
                                                         "known_parts": sorted(known_cooper_parts()), "skip_categories": catalog_done()}})
    if run.item_ids_json:
        item_query = item_query.filter(PriceItem.id.in_(run.item_ids or [0]))
    items = item_query.order_by(PriceItem.name).all()
    version = re.search(r"Updater/([\d.]+)", request.headers.get("User-Agent", ""))
    put_listener_version(version.group(1) if version else "1")
    return jsonify({"state":"running", "command":{"id":run.batch_id, "items":[{"id":item.id, "name":item.name, "part_number":item.cooper_part_number.strip(), "unit":item.unit,
                                                                               "current_price":item.price, "want_specs": wants_cooper_specs(item, bool(run.item_ids_json) and run.mode != "pictures")} for item in items]}})


@app.route("/api/local-cooper/commands/<int:batch_id>/heartbeat", methods=["POST"])
@local_cooper_api_required
def local_cooper_heartbeat(batch_id):
    batch = db.get_or_404(PriceSyncBatch, batch_id); run = batch.run
    if run is None or run.status not in ("queued", "running"):
        return jsonify({"error":"This command is no longer active."}), 409
    payload = request.get_json(silent=True) or {}
    run.status = "running"
    if isinstance(payload.get("current"), int): run.current = max(payload["current"], 0)
    if isinstance(payload.get("total"), int): run.total = max(payload["total"], 0)
    message = str(payload.get("message") or "").strip()
    if message: append_sync_log(run, message[:500])
    run.updated_at = datetime.utcnow(); db.session.commit()
    return jsonify({"ok": True})


@app.route("/api/local-cooper/commands/<int:batch_id>/failed", methods=["POST"])
@local_cooper_api_required
def local_cooper_command_failed(batch_id):
    batch = db.get_or_404(PriceSyncBatch, batch_id); run = batch.run
    payload = request.get_json(silent=True) or {}; message = str(payload.get("error") or "The local Cooper listener stopped unexpectedly.")[:255]
    if run:
        run.status = "failed"; run.error_message = message; append_sync_log(run, f"Stopped: {message}"); db.session.commit()
    return jsonify({"ok": True})


@app.route("/api/local-cooper/commands/<int:batch_id>/results", methods=["POST"])
@local_cooper_api_required
def local_cooper_command_results(batch_id):
    batch = db.get_or_404(PriceSyncBatch, batch_id)
    if batch.run is None or batch.run.status not in ("queued", "running"):
        return jsonify({"error":"This command is no longer accepting results."}), 409
    payload = request.get_json(silent=True) or {}; submitted = payload.get("results")
    if not isinstance(submitted, list) or not submitted or len(submitted) > 1000:
        return jsonify({"error":"Submit between 1 and 1,000 results."}), 400
    batch, matched, errors = store_local_cooper_results(submitted, batch)
    return jsonify({"batch_id":batch.id, "matched":matched, "errors":errors, "preview_url":url_for("cooper_sync_preview", batch_id=batch.id, _external=True)}), 201


def wants_cooper_specs(item, update_from_cooper):
    """Read Cooper's product page for this item? Always for Update from Cooper (selected items); in a full price check only
    for lights that have no lumens yet (their page is where the lumens are)."""
    if update_from_cooper:
        return True
    looks_like_light = any(word in item.name.lower() for word in LIGHT_WORDS) and not NOT_A_LIGHT.search(item.name)
    return looks_like_light and not item.light_lumens


SPEC_LUMENS = re.compile(r"lumen", re.IGNORECASE)


def lumens_from_specs(specs, *texts):
    """A light's lumens from Cooper's details (a field whose name mentions lumens), else from its title or description."""
    for key, value in specs.items():
        if SPEC_LUMENS.search(key):
            match = re.search(r"(\d{1,3}(?:,\d{3})+|\d{2,6})(?:\.\d+)?", str(value))
            if match:
                number = float(match.group(1).replace(",", ""))
                if 50 <= number <= 200000:
                    return number
    for text in texts:
        found = lighting.lumens_from_name(text)
        if found:
            return found
    return None


@app.route("/api/local-cooper/commands/<int:batch_id>/specs", methods=["POST"])
@local_cooper_api_required
def local_cooper_command_specs(batch_id):
    """What Cooper's product page lists for an item (lumens, watts, color temperature, ...), read while scanning. Saved at
    once, like pictures: details are not prices. Lumens typed by hand are never replaced."""
    batch = db.get_or_404(PriceSyncBatch, batch_id)
    if batch.run is None or batch.run.status not in ("queued", "running"):
        return jsonify({"error": "This command is no longer active."}), 409
    payload = request.get_json(silent=True) or {}
    item = db.session.get(PriceItem, payload.get("item_id")) if isinstance(payload.get("item_id"), int) else None
    if item is None or " ".join(str(payload.get("part_number") or "").casefold().split()) != " ".join(item.cooper_part_number.casefold().split()):
        return jsonify({"error": "Those details do not match a Pricing Sheet item's Cooper part number."}), 400
    raw = payload.get("specs") if isinstance(payload.get("specs"), dict) else {}
    specs = {}
    for key, value in list(raw.items())[:80]:
        key, value = " ".join(str(key).split())[:80], " ".join(str(value).split())[:300]
        if key and value and key.lower() != value.lower():
            specs[key] = value
    for label in ("title", "description", "manufacturer"):
        value = " ".join(str(payload.get(label) or "").split())[:600]
        if value:
            specs.setdefault(label.title(), value)
    url = str(payload.get("url") or "")[:400]
    if url.startswith("http"):
        item.product_url = url
    if specs:
        item.specs_json = json.dumps(specs)
    item.specs_at = datetime.utcnow()
    lumens = lumens_from_specs(specs, str(payload.get("title") or ""), str(payload.get("description") or ""), item.name)
    if lumens and item.lumens_source != "typed":
        item.lumens = lumens; item.lumens_source = "cooper"
    db.session.commit()
    return jsonify({"ok": True, "fields": len(specs), "lumens": item.lumens}), 201


@app.route("/api/local-cooper/commands/<int:batch_id>/image", methods=["POST"])
@local_cooper_api_required
def local_cooper_command_image(batch_id):
    """A product picture the listener captured while scanning. Saved at once (pictures need no price review),
    never over a picture someone uploaded by hand."""
    batch = db.get_or_404(PriceSyncBatch, batch_id)
    if batch.run is None or batch.run.status not in ("queued", "running"):
        return jsonify({"error": "This command is no longer active."}), 409
    payload = request.get_json(silent=True) or {}
    item = db.session.get(PriceItem, payload.get("item_id")) if isinstance(payload.get("item_id"), int) else None
    if item is None or " ".join(str(payload.get("part_number") or "").casefold().split()) != " ".join(item.cooper_part_number.casefold().split()):
        return jsonify({"error": "That picture does not match a Pricing Sheet item's Cooper part number."}), 400
    if item.image_source == "upload":
        return jsonify({"ok": True, "kept": "upload"})
    try:
        data = base64.b64decode(str(payload.get("data") or ""), validate=True)
    except (ValueError, TypeError):
        return jsonify({"error": "The picture was not valid base64."}), 400
    error = save_price_item_image(item, data, "cooper")
    if error:
        return jsonify({"error": error}), 400
    db.session.commit()
    return jsonify({"ok": True, "image": item.image_path}), 201


LISTENER_FILE = os.path.join(basedir, "tools", "cooper_price_listener.py")


def listener_latest_version():
    try:
        with open(LISTENER_FILE, encoding="utf-8") as handle:
            found = re.search(r'^LISTENER_VERSION = "([\d.]+)"', handle.read(), re.MULTILINE)
            return found.group(1) if found else ""
    except OSError:
        return ""


def put_listener_version(version):
    row = db.session.get(CompanySetting, "cooper_listener_version") or CompanySetting(key="cooper_listener_version")
    row.value = version
    db.session.add(row)
    db.session.commit()


@app.route("/settings/local-cooper/listener.py")
@login_required
def download_cooper_listener():
    return send_from_directory(os.path.join(basedir, "tools"), "cooper_price_listener.py", as_attachment=True,
                               download_name="cooper_price_listener.py", mimetype="text/x-python")


# ---------------- Cooper's catalog -> Unconfirmed items ----------------
UNCONFIRMED = "Unconfirmed"
CATALOG_BATCH, CATALOG_BATCH_MAX = 5000, 20000        # new items one "Add all items from Cooper" run adds before it stops
CATALOG_UNITS = {"ea", "ft", "box", "roll", "lb"}


def known_cooper_parts():
    """Every part number already on the Pricing Sheet (active or not), squashed for comparing."""
    parts = {canonical_part_number(row[0]) for row in db.session.query(PriceItem.cooper_part_number).filter(PriceItem.cooper_part_number != "")}
    parts |= {canonical_part_number(row[0]) for row in db.session.query(SupplierPartNumber.part_number)}
    return {p for p in parts if p}


def catalog_done():
    try:
        value = json.loads((db.session.get(CompanySetting, "cooper_catalog_done") or CompanySetting(value="[]")).value or "[]")
        return value if isinstance(value, list) else []
    except ValueError:
        return []


def add_catalog_product(product, known):
    """One product from Cooper's catalog as an Unconfirmed Pricing Sheet item. Returns the item, or None (known/unusable)."""
    part = str(product.get("part_number") or "").strip()[:100]
    key = canonical_part_number(part)
    if not key or key in known:
        return None
    try:
        price = float(product.get("source_price"))
        quantity = float(product.get("source_quantity") or 1)
    except (TypeError, ValueError):
        return None
    unit = normalize_pricing_unit(product.get("source_unit"))
    if price < 0 or quantity <= 0 or unit not in CATALOG_UNITS:
        return None
    name = " ".join(str(product.get("name") or part).split())[:160] or part
    lookup = normalize_item_name(name)
    if PriceItem.query.filter_by(lookup_key=lookup).first() is not None:
        name = f"{name[:150]} ({part})"[:180]
        lookup = normalize_item_name(name)
        if PriceItem.query.filter_by(lookup_key=lookup).first() is not None:
            return None
    source_category = " ".join(str(product.get("category") or "").split())[:60]
    item = PriceItem(name=name, lookup_key=lookup, category=UNCONFIRMED, unit=unit, price=round(price / quantity, 5),
                     labor_hours_per_unit=0, cooper_part_number=part, active=True,
                     notes=f"Added from Cooper's catalog {datetime.utcnow():%b %-d, %Y}" + (f" · Cooper: {source_category}" if source_category else ""))
    item.supplier_parts.append(SupplierPartNumber(supplier="Cooper Electric", part_number=part))
    db.session.add(item)
    known.add(key)
    return item


@app.route("/quoting/pricing/cooper-catalog", methods=["POST"])
@login_required
def start_cooper_catalog():
    """"Add all items from Cooper": queue a catalog crawl for the office listener."""
    check_csrf()
    expire_stale_cooper_runs()
    active = PriceSyncRun.query.filter(PriceSyncRun.status.in_(("queued", "running"))).first()
    if active:
        return jsonify({"error": "A Cooper job is already queued or running.", "batch_id": active.batch_id,
                        "status_url": url_for("cooper_sync_status", batch_id=active.batch_id)}), 409
    if request.form.get("restart"):
        row = db.session.get(CompanySetting, "cooper_catalog_done") or CompanySetting(key="cooper_catalog_done")
        row.value = "[]"; db.session.add(row)
    try:
        limit = min(max(int(request.form.get("batch") or CATALOG_BATCH), 1), CATALOG_BATCH_MAX)
    except ValueError:
        limit = CATALOG_BATCH
    batch = PriceSyncBatch(supplier="cooper", created_by=current_user)
    db.session.add(batch); db.session.flush()
    done = len(catalog_done())
    db.session.add(PriceSyncRun(batch=batch, mode="catalog", total=0, limit_items=limit, activity_log=json.dumps([
        f"Catalog run queued for up to {limit} new items: the office listener reads Cooper's categories and adds part numbers that are not "
        "already on the Pricing Sheet, as Unconfirmed." + (f" {done} categories finished earlier are skipped." if done else "")])))
    db.session.commit()
    return jsonify({"batch_id": batch.id, "status_url": url_for("cooper_sync_status", batch_id=batch.id),
                    "preview_url": url_for("pricing_sheet", category=UNCONFIRMED)})


# ---------------- Search Cooper from the quote (1.59.0) ----------------
# The user (Dec 7, 2026): "how can i avoid this process and just stay in the power house flow quote page the whole time?" A search
# typed on the quote is run on Cooper's own site by the office listener (signed in, the office's prices); every product it shows
# comes back as a Pricing Sheet item (new ones Unconfirmed, as the catalog adds them; existing ones as they are) with its picture,
# and the page offers Use this on each, which prices the line and confirms the item. Nothing is priced or confirmed by itself.
COOPER_SEARCH_MAX = 30            # products kept from one search
COOPER_SEARCH_PICKUP = 120        # seconds a search waits to be picked up before the page says the listener isn't answering
COOPER_SEARCH_VERSION = (2, 11)


def cooper_search_state(run):
    try:
        value = json.loads(run.search_json or "{}")
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def item_for_cooper_part(part):
    """The Pricing Sheet item with this Cooper part number (as typed on the item, or among its supplier part numbers), else None."""
    key = part.strip().lower()
    if not key:
        return None
    item = PriceItem.query.filter(db.func.lower(PriceItem.cooper_part_number) == key).order_by(PriceItem.active.desc(), PriceItem.id).first()
    if item is None:
        link = SupplierPartNumber.query.filter(db.func.lower(SupplierPartNumber.part_number) == key).first()
        item = link.price_item if link else None
    return item


@app.route("/quoting/cooper-search", methods=["POST"])
@login_required
def start_cooper_search():
    """Search Cooper for what was typed (the quote's Find it box): queued for the office listener, ahead of anything else waiting."""
    check_csrf()
    if not current_user.can("view_quoting"):
        abort(403)
    q = " ".join(request.form.get("q", "").split())[:80]
    if len(q) < 2:
        return jsonify({"error": "Type what to look for on Cooper first."}), 400
    expire_stale_cooper_runs()
    for run in PriceSyncRun.query.filter(PriceSyncRun.mode == "search", PriceSyncRun.status.in_(("queued", "running"))).all():
        if cooper_search_state(run).get("q", "").lower() == q.lower():           # asked already: watch that one
            return jsonify({"status_url": url_for("cooper_search_status", batch_id=run.batch_id)})
    batch = PriceSyncBatch(supplier="cooper", created_by=current_user)
    db.session.add(batch); db.session.flush()
    db.session.add(PriceSyncRun(batch=batch, mode="search", total=0, search_json=json.dumps({"q": q, "item_ids": []}),
                                activity_log=json.dumps([f"Search Cooper for “{q}”: waiting for the office listener."])))
    db.session.commit()
    return jsonify({"status_url": url_for("cooper_search_status", batch_id=batch.id)})


@app.route("/quoting/cooper-search/<int:batch_id>.json")
@login_required
def cooper_search_status(batch_id):
    """How a Cooper search is going and what it found, as Pricing Sheet items the quote can Use."""
    if not current_user.can("view_quoting"):
        abort(403)
    batch = db.get_or_404(PriceSyncBatch, batch_id)
    run = batch.run
    if run is None or run.mode != "search":
        abort(404)
    state = cooper_search_state(run)
    waiting = ""
    if run.status == "queued":
        busy = PriceSyncRun.query.filter(PriceSyncRun.status == "running", PriceSyncRun.id != run.id).first()
        age = (datetime.utcnow() - (run.updated_at or datetime.utcnow())).total_seconds()
        if busy is not None:
            waiting = {"catalog": "The office listener is reading Cooper's catalog; your search is next in line.",
                       "cart": "The office listener is filling a Cooper cart; your search is next in line."}.get(busy.mode, "The office listener is busy with a price check; your search is next in line.")
        elif age > COOPER_SEARCH_PICKUP:
            waiting = "The office listener hasn't picked it up. Is it running on the office computer (Settings → Local Cooper Updater)?"
    ids = [i for i in state.get("item_ids") or [] if isinstance(i, int)]
    items = {item.id: item for item in PriceItem.query.filter(PriceItem.id.in_(ids or [0])).all()}
    results = [{"id": str(item.id), "name": item.name, "price": round(item.price, 2), "unit": item.unit, "part": item.cooper_part_number,
                "kind": "From Cooper" + (", new to the Pricing Sheet" if item.category == UNCONFIRMED else ", already on the Pricing Sheet"),
                "no_price": not item.price or item.price <= 0, "profile": url_for("price_item_profile", item_id=item.id),
                "image": url_for("static", filename=item.image_path) if item.image_path else ""}
               for item in (items.get(i) for i in ids) if item is not None and item.active]
    try:
        said = (json.loads(run.activity_log or "[]") or [""])[-1]
    except ValueError:
        said = ""
    return jsonify({"status": run.status, "q": state.get("q", ""), "results": results, "waiting": waiting, "said": said,
                    "error": run.error_message if run.status == "failed" else "", "found": state.get("found", len(results))})


@app.route("/api/local-cooper/commands/<int:batch_id>/search", methods=["POST"])
@local_cooper_api_required
def local_cooper_search(batch_id):
    """What Cooper's search showed: every product becomes (or is found as) a Pricing Sheet item; the reply names each one's id so
    the listener can send its picture. A second post with finished ends the search."""
    batch = db.get_or_404(PriceSyncBatch, batch_id); run = batch.run
    if run is None or run.mode != "search" or run.status not in ("queued", "running"):
        return jsonify({"error": "This search is no longer active."}), 409
    payload = request.get_json(silent=True) or {}
    products = payload.get("products") or []
    if not isinstance(products, list) or len(products) > 100:
        return jsonify({"error": "Send up to 100 products."}), 400
    state = cooper_search_state(run)
    ids, parts, added = list(state.get("item_ids") or []), {}, 0
    for product in products[:COOPER_SEARCH_MAX]:
        if not isinstance(product, dict):
            continue
        part = str(product.get("part_number") or "").strip()[:100]
        item = item_for_cooper_part(part)
        if item is None:
            item = add_catalog_product(product, set())
            if item is not None:
                db.session.flush(); added += 1
        if item is None or not item.active:
            continue
        url = str(product.get("product_url") or "").strip()[:400]
        if url.startswith("http") and not item.product_url:
            item.product_url = url                                 # where it came from: Cooper's own page
        parts[part] = item.id
        if item.id not in ids:
            ids.append(item.id)
    state.update({"item_ids": ids, "found": len(ids), "added": state.get("added", 0) + added})
    if isinstance(payload.get("skipped"), int):
        state["skipped"] = payload["skipped"]
    run.search_json = json.dumps(state); run.status = "running"; run.current = len(ids)
    message = str(payload.get("message") or "").strip()
    if products:
        append_sync_log(run, f"Cooper showed {len(ids)} product{'s' if len(ids) != 1 else ''}" + (f" ({added} new to the Pricing Sheet)" if added else "") + ".")
    if message:
        append_sync_log(run, message[:300])
    if payload.get("finished"):
        run.status = "complete"
        if not ids:
            append_sync_log(run, f"Cooper found nothing for “{state.get('q', '')}”.")
    run.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"items": parts, "found": len(ids)}), 201


@app.route("/api/local-cooper/commands/<int:batch_id>/catalog", methods=["POST"])
@local_cooper_api_required
def local_cooper_catalog(batch_id):
    """Products found by a catalog run, in batches. Only part numbers not already on the sheet are added."""
    batch = db.get_or_404(PriceSyncBatch, batch_id); run = batch.run
    if run is not None and run.mode == "catalog" and run.status == "complete" and run.limit_items and run.current >= run.limit_items:
        return jsonify({"added": 0, "skipped": 0, "total_added": run.current, "stop": True}), 200
    if run is None or run.mode != "catalog" or run.status not in ("queued", "running"):
        return jsonify({"error": "This catalog run is no longer active."}), 409
    payload = request.get_json(silent=True) or {}
    products = payload.get("products") or []
    if not isinstance(products, list) or len(products) > 500:
        return jsonify({"error": "Send up to 500 products at a time."}), 400
    known = known_cooper_parts()
    room = (run.limit_items - run.current) if run.limit_items else len(products)
    added = 0
    for product in products:
        if added >= room:
            break                              # this run's batch is full: the rest are found again next run
        if isinstance(product, dict) and add_catalog_product(product, known) is not None:
            added += 1
    done = catalog_done()
    for url in payload.get("categories_done") or []:
        if isinstance(url, str) and url not in done:
            done.append(url[:300])
    row = db.session.get(CompanySetting, "cooper_catalog_done") or CompanySetting(key="cooper_catalog_done")
    row.value = json.dumps(done); db.session.add(row)
    run.status = "running"; run.current += added
    if isinstance(payload.get("categories_total"), int):
        run.total = payload["categories_total"]
    message = str(payload.get("message") or "").strip()
    if added or message:
        append_sync_log(run, (f"Added {added} new item{'s' if added != 1 else ''}. " if added else "") + message[:300])
    full = bool(run.limit_items) and run.current >= run.limit_items
    if full and run.status != "complete":
        run.status = "complete"
        append_sync_log(run, f"This run's batch is full: {run.current} new Unconfirmed items added. Press Add all items from Cooper again for the next {run.limit_items}.")
    elif payload.get("finished") and run.status != "complete":
        run.status = "complete"
        append_sync_log(run, f"Catalog run finished: {run.current} new Unconfirmed item{'s' if run.current != 1 else ''} on the Pricing Sheet.")
    run.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"added": added, "skipped": len(products) - added, "total_added": run.current, "stop": full}), 201


@app.route("/quoting/pricing/unconfirmed-switch", methods=["POST"])
@login_required
def unconfirmed_switch():
    check_csrf()
    row = db.session.get(CompanySetting, "caden_unconfirmed") or CompanySetting(key="caden_unconfirmed")
    row.value = "1" if request.form.get("on") == "1" else "0"
    db.session.add(row); db.session.commit()
    flash("Caden will " + ("use matching Unconfirmed items (up to 60 per quote)." if row.value == "1" else "not use Unconfirmed items.") , "success")
    return redirect(url_for("pricing_sheet"))


@app.route("/quoting/pricing/move-selected", methods=["POST"])
@login_required
def move_selected_price_items():
    check_csrf()
    category = " ".join(request.form.get("category", "").split())[:100]
    ids = {int(v) for v in request.form.get("item_ids", "").split(",") if v.strip().isdigit()}
    if not category or not ids:
        flash("Select items and type a category.", "error")
        return redirect(request.referrer or url_for("pricing_sheet"))
    moved = PriceItem.query.filter(PriceItem.id.in_(ids), PriceItem.active.is_(True)).update({"category": category}, synchronize_session=False)
    db.session.commit()
    flash(f"Moved {moved} item{'s' if moved != 1 else ''} to {category}.", "success")
    return redirect(request.referrer or url_for("pricing_sheet"))


def caden_uses_unconfirmed():
    row = db.session.get(CompanySetting, "caden_unconfirmed")
    return row is None or row.value != "0"


def relevant_unconfirmed(texts, limit=60):
    """The Unconfirmed items whose names share the most words with the job and the conversation."""
    words = {w for w in re.findall(r"[a-z0-9]{3,}", " ".join(texts).lower()) if w not in SCOPE_FILLER}
    if not words:
        return []
    scored = []
    for item in PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.category == UNCONFIRMED).all():
        name_words = set(re.findall(r"[a-z0-9]{3,}", item.name.lower()))
        score = len(words & name_words)
        if score:
            scored.append((score, item.name, item))
    return [item for score, name, item in sorted(scored, key=lambda row: (-row[0], row[1]))[:limit]]


@app.route("/api/local-cooper/results", methods=["POST"])
@local_cooper_api_required
def local_cooper_results():
    payload = request.get_json(silent=True) or {}
    submitted = payload.get("results")
    if not isinstance(submitted, list) or not submitted:
        return jsonify({"error": "Submit a non-empty results list."}), 400
    if len(submitted) > 1000:
        return jsonify({"error": "A single price batch cannot exceed 1,000 items."}), 400

    batch, matched_count, error_count = store_local_cooper_results(submitted)
    return jsonify({
        "batch_id": batch.id,
        "matched": matched_count,
        "errors": error_count,
        "preview_url": url_for("cooper_sync_preview", batch_id=batch.id, _external=True),
    }), 201


@app.route("/settings/roles")
@login_required
def roles():
    admin, employee = two_roles()
    return render_template("roles.html", admin_role=admin, employee_role=employee,
                           admins=[u for u in User.query.order_by(User.username).all() if u.role_id == admin.id],
                           employees=[u for u in User.query.order_by(User.username).all() if u.role_id == employee.id])


@app.route("/settings/roles/<int:role_id>", methods=["POST"])
@login_required
def update_role(role_id):
    check_csrf(); role = db.get_or_404(Role, role_id)
    if role.is_admin:
        flash("Administrator permissions always remain enabled.", "error"); return redirect(url_for("roles"))
    fields = ["view_quoting","view_pricing","view_services","view_clients","view_jobs","view_schedule","view_all_schedules","view_sales","view_time","view_all_timesheets","view_tasks","view_training","view_finance","view_expenses"]
    for field in fields: setattr(role, field, request.form.get(field) == "on")
    db.session.commit(); flash(f"Saved {role.name} permissions.", "success")
    return redirect(url_for("roles"))


@app.route("/settings/agents/new", methods=["POST"])
@login_required
def create_agent():
    check_csrf()
    name = request.form.get("name", "").strip()
    if not name:
        flash("Agent name is required.", "error")
        return redirect(url_for("settings"))
    agent = AiAgent(name=name, role=request.form.get("role", "").strip() or "AI Agent", identity=request.form.get("identity", "").strip())
    db.session.add(agent)
    db.session.commit()
    flash(f'Created agent "{name}".', "success")
    return redirect(url_for("edit_agent", agent_id=agent.id))


@app.route("/settings/agents/<int:agent_id>", methods=["GET", "POST"])
@login_required
def edit_agent(agent_id):
    agent = db.get_or_404(AiAgent, agent_id)
    if request.method == "POST":
        check_csrf()
        agent.name = request.form.get("name", "").strip() or agent.name
        agent.role = request.form.get("role", "").strip() or "AI Agent"
        agent.identity = request.form.get("identity", "").strip()
        agent.prompt = request.form.get("prompt", "").strip()
        agent.active = request.form.get("active") == "on"
        db.session.commit()
        flash(f'Saved {agent.name}.', "success")
        return redirect(url_for("edit_agent", agent_id=agent.id))
    return render_template("agent_form.html", agent=agent)


@app.route("/settings/agents/<int:agent_id>/knowledge", methods=["POST"])
@login_required
def add_agent_knowledge(agent_id):
    check_csrf()
    agent = db.get_or_404(AiAgent, agent_id)
    title = request.form.get("title", "").strip()
    content = request.form.get("content", "").strip()
    if not title or not content:
        flash("Knowledge title and content are required.", "error")
    else:
        db.session.add(AgentKnowledge(agent=agent, title=title, category=request.form.get("category", "").strip() or "General", content=content))
        db.session.commit()
        flash("Knowledge added.", "success")
    return redirect(url_for("edit_agent", agent_id=agent.id))


@app.route("/settings/knowledge/<int:entry_id>/edit", methods=["POST"])
@login_required
def edit_agent_knowledge(entry_id):
    check_csrf()
    entry = db.get_or_404(AgentKnowledge, entry_id)
    entry.title = request.form.get("title", "").strip() or entry.title
    entry.category = request.form.get("category", "").strip() or "General"
    entry.content = request.form.get("content", "").strip() or entry.content
    entry.active = request.form.get("active") == "on"
    db.session.commit()
    flash("Knowledge entry updated.", "success")
    return redirect(url_for("edit_agent", agent_id=entry.agent_id))


@app.route("/settings/knowledge/<int:entry_id>/delete", methods=["POST"])
@login_required
def delete_agent_knowledge(entry_id):
    check_csrf()
    entry = db.get_or_404(AgentKnowledge, entry_id)
    agent_id = entry.agent_id
    db.session.delete(entry)
    db.session.commit()
    flash("Knowledge entry deleted.", "success")
    return redirect(url_for("edit_agent", agent_id=agent_id))


@app.route("/settings/agents/<int:agent_id>/files", methods=["POST"])
@login_required
def upload_agent_file(agent_id):
    check_csrf()
    agent = db.get_or_404(AiAgent, agent_id)
    upload = request.files.get("reference_file")
    if not upload or not upload.filename:
        flash("Choose a reference file.", "error")
        return redirect(url_for("edit_agent", agent_id=agent.id))
    extension = os.path.splitext(upload.filename)[1].lower()
    if extension not in {".txt", ".md", ".csv", ".pdf"}:
        flash("Reference files must be TXT, MD, CSV, or PDF.", "error")
        return redirect(url_for("edit_agent", agent_id=agent.id))
    upload_dir = os.path.join(basedir, "static", "uploads", "agents", str(agent.id))
    os.makedirs(upload_dir, exist_ok=True)
    stored_name = f"{secrets.token_hex(8)}-{secure_filename(upload.filename)}"
    path = os.path.join(upload_dir, stored_name)
    upload.save(path)
    try:
        extracted = extract_reference_text(path, extension)
    except Exception:
        app.logger.exception("Reference extraction failed")
        extracted = ""
    db.session.add(AgentReferenceFile(agent=agent, original_name=upload.filename, stored_name=stored_name, extracted_text=extracted))
    db.session.commit()
    flash("Reference uploaded and indexed for this agent." if extracted else "File uploaded, but no readable text was found.", "success" if extracted else "error")
    return redirect(url_for("edit_agent", agent_id=agent.id))


@app.route("/settings/agent-files/<int:file_id>/delete", methods=["POST"])
@login_required
def delete_agent_file(file_id):
    check_csrf()
    reference = db.get_or_404(AgentReferenceFile, file_id)
    agent_id = reference.agent_id
    path = os.path.join(basedir, "static", "uploads", "agents", str(agent_id), reference.stored_name)
    if os.path.isfile(path):
        os.remove(path)
    db.session.delete(reference)
    db.session.commit()
    flash("Reference file removed.", "success")
    return redirect(url_for("edit_agent", agent_id=agent_id))


@app.route("/settings/add-user", methods=["POST"])
@login_required
def add_user():
    check_csrf()
    username = request.form.get("username", "").strip()
    password = request.form.get("password", "")
    confirm = request.form.get("confirm", "")

    error = validate_new_account(username, password, confirm)
    if error:
        field = "confirm" if "match" in error else "password" if "Password" in error else "username"
        if wants_json():
            return jsonify({"ok": False, "error": error, "field": field}), 400
        flash(error, "error")
        return redirect(url_for("settings") + "#add-user")

    admin_role, employee_role = two_roles()
    role = db.session.get(Role, request.form.get("role_id", type=int))
    role = role if role in (admin_role, employee_role) else employee_role
    user = User(username=username, role=role, hourly_rate=max(request.form.get("hourly_rate", type=float) or 0, 0))
    user.set_password(password)
    db.session.add(user)
    db.session.commit()
    flash(f'Added user "{username}".', "success")
    if wants_json():
        return jsonify({"ok": True, "message": f'Added "{username}".', "reload": True})
    return redirect(url_for("settings") + "#users")


# ---------------- Two roles: Admin and Employee ----------------
# Everyone is an Admin (sees everything) or an Employee: the working pages, but not Settings (users, pay rates, AI agents,
# the Cooper connection, releases), job analytics, Finance, other people's timesheets, the labor rate and the Labor
# calculator, or Cooper's price updates. The older custom roles (Office, Foreman, Installer, ...) are kept in the database,
# unused: two_roles_once() moved everybody onto these two once.
EMPLOYEE_ROLE = "Employee"
EMPLOYEE_PERMISSIONS = dict(is_admin=False, view_quoting=True, view_pricing=True, view_services=True, view_clients=True, view_jobs=True,
                            view_schedule=True, view_all_schedules=True, view_time=True, view_all_timesheets=False, view_tasks=True,
                            view_training=True, view_finance=False, view_expenses=False, view_sales=True, manage_users=False, manage_agents=False)


def two_roles():
    """(the Admin role, the Employee role), made when missing."""
    admin = Role.query.filter_by(name="Admin").first() or Role.query.filter_by(is_admin=True).order_by(Role.id).first()
    employee = Role.query.filter_by(name=EMPLOYEE_ROLE).first()
    if employee is None:
        employee = Role(name=EMPLOYEE_ROLE, **EMPLOYEE_PERMISSIONS)
        db.session.add(employee); db.session.flush()
    for key, value in EMPLOYEE_PERMISSIONS.items():      # the Employee role is always exactly this
        setattr(employee, key, value)
    return admin, employee


def two_roles_once():
    """Once: every user on an admin role -> Admin, everyone else -> Employee. Old roles stay, unused."""
    admin, employee = two_roles()
    if db.session.get(CompanySetting, "two_roles_once") is not None:
        return
    for user in User.query.all():
        user.role = admin if (user.role and user.role.is_admin) else employee
    db.session.add(CompanySetting(key="two_roles_once", value=datetime.utcnow().isoformat(timespec="seconds")))


def is_admin_user(user=None):
    user = user or current_user
    return bool(getattr(user, "is_authenticated", False) and user.role and user.role.is_admin)


app.jinja_env.globals["is_admin"] = is_admin_user
app.jinja_env.globals["today_iso"] = lambda: date.today().isoformat()


@app.route("/settings/users/<int:user_id>", methods=["POST"])
@login_required
def update_user(user_id):
    check_csrf(); user = db.get_or_404(User, user_id)
    role = db.session.get(Role, request.form.get("role_id", type=int))
    if role and role.id in {r.id for r in two_roles()}:
        others = User.query.join(Role).filter(Role.is_admin.is_(True), User.id != user.id).count()
        if not role.is_admin and user.role and user.role.is_admin and others == 0:
            if wants_json():
                return jsonify({"ok": False, "error": "Keep at least one Admin: make someone else an Admin first.", "field": "role_id"}), 400
            flash("Keep at least one Admin: make someone else an Admin first.", "error"); return redirect(url_for("settings") + "#user-row-%d" % user.id)
        user.role = role
    try:
        rate = float(request.form.get("hourly_rate", "0") or 0)
    except ValueError:
        rate = -1
    if rate < 0:
        if wants_json():
            return jsonify({"ok": False, "error": "The hourly rate must be a number, 0 or more.", "field": "hourly_rate"}), 400
        flash("The hourly rate must be a number, 0 or more.", "error"); return redirect(url_for("settings") + "#user-row-%d" % user.id)
    user.hourly_rate = rate
    db.session.commit()
    if wants_json():
        return jsonify({"ok": True, "message": "Saved"})
    flash(f"Updated {user.username}.", "success")
    return redirect(url_for("settings") + "#user-row-%d" % user.id)


@app.route("/settings/reset-password/<int:user_id>", methods=["POST"])
@login_required
def reset_password(user_id):
    check_csrf()
    user = db.session.get(User, user_id)
    if not user:
        abort(404)

    password = request.form.get("password", "")
    confirm = request.form.get("confirm", "")

    problem = ("New password must be at least 8 characters.", "password") if len(password) < 8 else \
        ("Passwords didn't match.", "confirm") if password != confirm else None
    if problem:
        if wants_json():
            return jsonify({"ok": False, "error": problem[0], "field": problem[1]}), 400
        flash(problem[0], "error")
        return redirect(url_for("settings") + "#user-row-%d" % user.id)

    user.set_password(password)
    db.session.commit()
    if wants_json():
        return jsonify({"ok": True, "message": "Password set", "clear": True})
    flash(f'Password updated for "{user.username}".', "success")
    return redirect(url_for("settings") + "#user-row-%d" % user.id)


@app.route("/settings/delete-user/<int:user_id>", methods=["POST"])
@login_required
def delete_user(user_id):
    check_csrf()
    user = db.session.get(User, user_id)
    if not user:
        abort(404)

    if User.query.count() <= 1:
        flash("Can't delete the last remaining user.", "error")
        return redirect(url_for("settings"))
    if ClockSession.query.filter_by(user_id=user.id).first():
        flash("This user has timesheet history and cannot be removed. Keep the account for payroll records.", "error")
        return redirect(url_for("settings"))

    was_self = user.id == current_user.id
    username = user.username
    Job.query.filter_by(assigned_user_id=user.id).update({"assigned_user_id": None})
    Quote.query.filter_by(created_by_user_id=user.id).update({"created_by_user_id": None})
    WorkTask.query.filter_by(assigned_user_id=user.id).update({"assigned_user_id": None})
    WorkTask.query.filter_by(created_by_user_id=user.id).update({"created_by_user_id": None})
    Training.query.filter_by(created_by_user_id=user.id).update({"created_by_user_id": None})
    BugReport.query.filter_by(created_by_user_id=user.id).update({"created_by_user_id": None})
    JobMaterialOrder.query.filter_by(selected_by_user_id=user.id).update({"selected_by_user_id": None})
    db.session.delete(user)
    db.session.commit()
    flash(f'Removed user "{username}".', "success")

    if was_self:
        logout_user()
        return redirect(url_for("login"))
    return redirect(url_for("settings"))


# ---------------- Helpers ----------------

def validate_new_account(username, password, confirm):
    if not username or len(username) < 3:
        return "Username must be at least 3 characters."
    if User.query.filter_by(username=username).first():
        return f'The username "{username}" is already taken.'
    if len(password) < 8:
        return "Password must be at least 8 characters."
    if password != confirm:
        return "Passwords didn't match."
    return None


def normalize_item_name(name):
    return " ".join(name.casefold().split())


def canonical_item_name(name):
    return " ".join(re.sub(r"[^a-z0-9]+", " ", str(name or "").casefold()).split())


def duplicate_name_key(name):
    """A name as the duplicate check compares it: like canonical_item_name, but a fraction character keeps its numbers
    ("1 ¼” PVC 90" reads "1 1 4 pvc 90", never "1 pvc 90", so it is not the same item as "1" PVC 90")."""
    return canonical_item_name(unicodedata.normalize("NFKC", str(name or "")))


def canonical_part_number(value):
    return re.sub(r"[^a-z0-9]", "", str(value or "").casefold())


def find_near_duplicate_price_items(items, limit=60):
    """Find likely naming mistakes without merging or changing any records."""
    pairs = []
    for position, left in enumerate(items):
        left_key = canonical_item_name(left.name)
        left_tokens = set(left_key.split())
        if not left_key:
            continue
        for right in items[position + 1:]:
            right_key = canonical_item_name(right.name)
            if not right_key:
                continue
            right_tokens = set(right_key.split())
            ratio = SequenceMatcher(None, left_key, right_key).ratio()
            contained = left_key in right_key or right_key in left_key
            overlap = len(left_tokens & right_tokens) / max(1, min(len(left_tokens), len(right_tokens)))
            same_part = any(
                canonical_item_name(a.supplier) == canonical_item_name(b.supplier)
                and canonical_part_number(a.part_number)
                and canonical_part_number(a.part_number) == canonical_part_number(b.part_number)
                for a in left.supplier_parts for b in right.supplier_parts
            )
            if same_part:
                score, reason = 1.0, "Same supplier part number"
            elif contained and min(len(left_key), len(right_key)) >= 3:
                score, reason = max(.9, ratio), "One name contains the other"
            elif ratio >= .74 or (overlap >= .75 and bool(left_tokens & right_tokens)):
                score, reason = max(ratio, overlap * .9), "Names are very similar"
            else:
                continue
            pairs.append({"left": left, "right": right, "score": round(score * 100), "reason": reason})
    pairs.sort(key=lambda pair: (-pair["score"], canonical_item_name(pair["left"].name), canonical_item_name(pair["right"].name)))
    return pairs[:limit]


def _sheet_keys_before_flush(session, flush_context, instances):
    """1.82.0: every Pricing Sheet item and supplier part number keeps the keys the duplicate check looks up (one place, so no way
    of adding or renaming an item can miss them)."""
    for obj in list(session.new) + list(session.dirty):
        if isinstance(obj, PriceItem):
            dup, part = duplicate_name_key(obj.name), canonical_part_number(obj.cooper_part_number)
            if obj.dup_key != dup:
                obj.dup_key = dup
            if obj.part_key != part:
                obj.part_key = part
        elif isinstance(obj, SupplierPartNumber):
            part, supplier = canonical_part_number(obj.part_number), canonical_item_name(obj.supplier)
            if obj.part_key != part:
                obj.part_key = part
            if obj.supplier_key != supplier:
                obj.supplier_key = supplier


sa_event.listen(db.session, "before_flush", _sheet_keys_before_flush)


def fill_sheet_keys(batch=5000, commit=True):
    """Keys for rows written without the flush hook (before 1.82.0, or a bulk insert): only rows still missing one, a batch at a
    time, plain UPDATEs. Quick when there is nothing to fill (an index on each key)."""
    filled = 0
    while True:
        rows = db.session.query(PriceItem.id, PriceItem.name, PriceItem.cooper_part_number).filter(
            db.or_(PriceItem.dup_key.is_(None), PriceItem.part_key.is_(None))).limit(batch).all()
        if not rows:
            break
        db.session.execute(PriceItem.__table__.update().where(PriceItem.__table__.c.id == db.bindparam("row_id")).values(
            dup_key=db.bindparam("b_dup"), part_key=db.bindparam("b_part")),
            [{"row_id": i, "b_dup": duplicate_name_key(n), "b_part": canonical_part_number(c)} for i, n, c in rows])
        filled += len(rows)
    while True:
        rows = db.session.query(SupplierPartNumber.id, SupplierPartNumber.supplier, SupplierPartNumber.part_number).filter(
            db.or_(SupplierPartNumber.part_key.is_(None), SupplierPartNumber.supplier_key.is_(None))).limit(batch).all()
        if not rows:
            break
        db.session.execute(SupplierPartNumber.__table__.update().where(SupplierPartNumber.__table__.c.id == db.bindparam("row_id")).values(
            part_key=db.bindparam("b_part"), supplier_key=db.bindparam("b_supplier")),
            [{"row_id": i, "b_part": canonical_part_number(n), "b_supplier": canonical_item_name(sup)} for i, sup, n in rows])
        filled += len(rows)
    if filled and commit:
        db.session.commit()
    return filled


def find_duplicate_price_item(name, cooper_part_number="", exclude_id=None, include_inactive=True, supplier_parts=None):
    """The first item (lowest id) with the same name, the same Cooper part number, or one of the same supplier part numbers.
    1.82.0 (the user, Dec 11, 2026: "adding a new pricing sheet item should be instant"): looked up by the indexed keys
    (`dup_key`, `part_key`) instead of reading every item, which took seconds once Cooper's catalog was on the sheet."""
    fill_sheet_keys(commit=False)               # inside the caller's save: its own commit keeps them
    name_key = duplicate_name_key(name)
    part_key = canonical_part_number(cooper_part_number)
    wanted = {(canonical_item_name(supplier), canonical_part_number(number)) for supplier, number in supplier_parts or []
              if canonical_part_number(number)}
    found = []
    matches = [PriceItem.dup_key == name_key] if name_key else []
    if part_key:
        matches.append(PriceItem.part_key == part_key)
    if matches:
        rows = db.session.query(PriceItem.id).filter(db.or_(*matches))
        if not include_inactive:
            rows = rows.filter(PriceItem.active.is_(True))
        if exclude_id:
            rows = rows.filter(PriceItem.id != exclude_id)
        found.extend(item_id for (item_id,) in rows.order_by(PriceItem.id).limit(1))
    if wanted:
        parts = db.session.query(SupplierPartNumber.price_item_id, SupplierPartNumber.supplier_key, SupplierPartNumber.part_key).filter(
            SupplierPartNumber.part_key.in_({number for _supplier, number in wanted}))
        if not include_inactive:
            parts = parts.join(PriceItem, PriceItem.id == SupplierPartNumber.price_item_id).filter(PriceItem.active.is_(True))
        found.extend(item_id for item_id, supplier, number in parts
                     if item_id != exclude_id and (supplier, number) in wanted)
    return db.session.get(PriceItem, min(found)) if found else None


def next_job_number():
    highest = db.session.query(db.func.max(Job.job_number)).scalar()
    return max((highest or 699) + 1, 700)


def supplier_key_path():
    return os.path.join(basedir, "instance", "supplier-credentials.key")


def supplier_cipher():
    path = supplier_key_path()
    if not os.path.exists(path):
        key = Fernet.generate_key()
        with open(path, "wb") as key_file:
            key_file.write(key)
        os.chmod(path, stat.S_IRUSR | stat.S_IWUSR)
    with open(path, "rb") as key_file:
        return Fernet(key_file.read().strip())


def encrypt_supplier_password(password):
    return supplier_cipher().encrypt(password.encode("utf-8")).decode("ascii")


def decrypt_supplier_password(encrypted):
    try:
        return supplier_cipher().decrypt(encrypted.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:
        raise RuntimeError("The stored Cooper password cannot be decrypted. Enter it again in Cooper Account.") from exc


def mask_supplier_username(username):
    if "@" not in username:
        return username[:2] + "••••" if len(username) > 2 else "••••"
    local, domain = username.split("@", 1)
    return (local[:2] + "••••@" + domain) if local else "••••@" + domain


def supplier_error_message(error):
    message = str(error).strip()
    if isinstance(error, httpx.TimeoutException): return "Cooper did not respond before the timeout."
    if isinstance(error, httpx.HTTPError): return "Cooper could not be reached from the server."
    return (message or "Unknown Cooper connection error.")[:240]


def append_sync_log(run, message):
    try: entries = json.loads(run.activity_log or "[]")
    except (TypeError, json.JSONDecodeError): entries = []
    entries.append(f"{datetime.now().strftime('%H:%M:%S')} — {message}")
    run.activity_log = json.dumps(entries[-100:])
    run.updated_at = datetime.utcnow()
    db.session.commit()


def run_cooper_price_sync(flask_app, batch_id):
    with flask_app.app_context():
        batch = db.session.get(PriceSyncBatch, batch_id)
        run = batch.run
        run.status = "running"; append_sync_log(run, "Opening Cooper's public product search…")
        try:
            with CooperBrowserPricingClient(activity=lambda message: append_sync_log(run, message)) as supplier:
                supplier.open_search()
                items = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.cooper_part_number != "").order_by(PriceItem.name).all()
                for index, item in enumerate(items, 1):
                    append_sync_log(run, f"Searching {item.cooper_part_number.strip()} — {item.name}")
                    row = PriceSyncRow(batch=batch, price_item=item, part_number=item.cooper_part_number.strip(), old_price=item.price)
                    try:
                        match = supplier.fetch_price(row.part_number, requested_unit=item.unit)
                        if match:
                            row.new_price = match["price"]; row.matched_name = match["name"]; row.status = "matched"
                            row.message = match.get("message") or f"Found ${row.new_price:,.2f}."
                        else:
                            row.status = "not_found"; row.message = "No exact Cooper part-number match."
                            append_sync_log(run, f"Part {row.part_number}: no exact Cooper match; existing price left unchanged.")
                    except Exception as exc:
                        row.status = "error"; row.message = supplier_error_message(exc)
                        append_sync_log(run, f"Part {row.part_number} error: {row.message}")
                    db.session.add(row); run.current = index; db.session.commit()
            run.status = "complete"; append_sync_log(run, "Price check complete. Review the preview before applying changes.")
        except Exception as exc:
            message = supplier_error_message(exc)
            run.status = "failed"; run.error_message = message
            append_sync_log(run, f"Stopped: {message}")


class CooperBrowserPricingClient:
    BASE_URL = "https://www.cooper-electric.com"

    def __init__(self, username=None, password=None, activity=None):
        self.activity = activity or (lambda _message: None)
        self.playwright = self.browser = self.page = None

    def __enter__(self):
        try:
            from playwright.sync_api import sync_playwright
        except ImportError as exc:
            raise RuntimeError("Browser support is not installed. Run pip install -r requirements.txt.") from exc
        self.playwright = sync_playwright().start()
        chromium_path = os.environ.get("CHROMIUM_PATH") or ("/usr/bin/chromium" if os.path.exists("/usr/bin/chromium") else None)
        options = {"headless":True, "args":["--disable-gpu", "--no-sandbox", "--disable-dev-shm-usage"]}
        if chromium_path: options["executable_path"] = chromium_path
        self.browser = self.playwright.chromium.launch(**options)
        self.page = self.browser.new_page(viewport={"width":1280,"height":900})
        self.page.set_default_timeout(20000)
        self.activity(f"Browser started in private background mode at 1280×900 using {chromium_path or 'Playwright Chromium'}.")
        return self

    def __exit__(self, *_):
        if self.browser: self.browser.close()
        if self.playwright: self.playwright.stop()

    def accept_cookies(self):
        for label in ("Accept All", "Accept all", "Allow all"):
            button = self.page.get_by_role("button", name=label, exact=True)
            try:
                if button.count() and button.first.is_visible():
                    self.activity("Cookie notice found — clicking Accept All.")
                    button.first.click(); self.page.wait_for_timeout(500); return True
            except Exception:
                continue
        self.activity("Cookie notice is already accepted or was not shown.")
        return False

    def first_visible(self, selectors, description):
        for selector in selectors:
            locator = self.page.locator(selector)
            for index in range(locator.count()):
                candidate = locator.nth(index)
                try:
                    if candidate.is_visible():
                        return candidate
                except Exception:
                    continue
        raise RuntimeError(f"Cooper page loaded, but the visible {description} could not be found.")

    def open_search(self):
        self.activity(f"Navigating to {self.BASE_URL}")
        self.page.goto(self.BASE_URL, wait_until="domcontentloaded", timeout=35000)
        self.activity(f"Loaded URL: {self.page.url}")
        self.activity(f"Page title: {self.page.title() or '(no title)'}")
        self.accept_cookies()
        self.activity("Cooper's public catalog is ready — no sign-in or search-bar lookup required.")
        return True

    def login(self):
        return self.open_search()

    @staticmethod
    def parse_search_results(html, part_number, requested_unit="ea"):
        soup = BeautifulSoup(html, "html.parser")
        target = " ".join(str(part_number).casefold().split())
        for card in soup.select("#productSearchResults div.product.productCard, div.product.productCard"):
            product_id = " ".join((card.get("data-product-id") or "").casefold().split())
            part_node = card.select_one("small.block b, small b")
            displayed_part = " ".join(part_node.get_text(" ", strip=True).casefold().split()) if part_node else ""
            if target not in {product_id, displayed_part}:
                continue

            # Cooper currently spells this class `pricerPerQty`. Prefer its
            # numeric data attribute so formatting and currency icons do not
            # affect parsing, while retaining text parsing as a fallback.
            price_node = card.select_one("span.pricerPerQty, span.pricePerQty, [data-analytics-price]")
            raw_price = (price_node.get("data-analytics-price") or "").strip() if price_node else ""
            if raw_price:
                try:
                    source_price = float(raw_price.replace(",", ""))
                except ValueError:
                    source_price = None
            else:
                price_match = re.search(r"\$\s*([0-9][0-9,]*\.\d{2})", price_node.get_text(" ", strip=True) if price_node else "")
                source_price = float(price_match.group(1).replace(",", "")) if price_match else None
            if source_price is None:
                raise RuntimeError("Exact item found, but Cooper did not provide a public price.")

            uom_texts = [node.get_text(" ", strip=True) for node in card.select("small.priceUOM")]
            uom_text = " ".join(uom_texts)
            price = source_price
            message = f"Found ${source_price:,.2f}."
            if requested_unit == "ft":
                thousand_feet = re.search(r"\(?\s*([0-9,]+)\s*ft\s*\)?", uom_text, re.IGNORECASE)
                if thousand_feet:
                    source_feet = float(thousand_feet.group(1).replace(",", ""))
                    if source_feet > 1:
                        price = source_price / source_feet
                        message = (
                            f"Cooper ${source_price:,.2f} per {source_feet:,.0f} ft "
                            f"→ ${price:,.5f} per ft."
                        )

            heading = card.select_one("[data-analytics-description]") or card.find(["h2", "h3", "h4"]) or card.select_one(".upper a") or card.find("a")
            name = (heading.get("data-analytics-description") or heading.get_text(" ", strip=True)) if heading else str(part_number)
            return {
                "price": price,
                "source_price": source_price,
                "source_uom": uom_text,
                "name": name,
                "message": message,
            }
        return None

    def fetch_price(self, part_number, requested_unit="ea"):
        # Cooper's public header form submits a GET request to /product/search.
        # Navigate to that endpoint directly so header, responsive-layout, or
        # cookie-banner changes cannot prevent a price check from starting.
        search_url = f"{self.BASE_URL}/product/search?q={quote_plus(str(part_number).strip())}"
        self.activity(f"Part {part_number}: Pricing Sheet unit is '{requested_unit}'.")
        self.activity(f"Navigating directly to {search_url}")
        self.page.goto(search_url, wait_until="domcontentloaded", timeout=35000)
        self.activity(f"Loaded URL: {self.page.url}")
        self.activity(f"Page title: {self.page.title() or '(no title)'}")
        self.accept_cookies()
        cards = self.page.locator("#productSearchResults div.product.productCard")
        self.activity("Waiting up to 20 seconds for Cooper product results to appear…")
        try:
            cards.first.wait_for(state="attached", timeout=20000)
        except Exception as exc:
            visible_text = " ".join(self.page.locator("body").inner_text().split())[:240]
            raise RuntimeError(
                f"No product cards appeared within 20 seconds. URL: {self.page.url[:160]}; "
                f"title: {self.page.title()[:80]}; page text: {visible_text or '(blank page)'}"
            ) from exc
        if "/product/search" not in self.page.url:
            raise RuntimeError(
                f"Cooper redirected the public search to {self.page.url[:160]} "
                f"(page title: {self.page.title()[:80]})."
            )
        card_count = cards.count()
        self.activity(f"Cooper returned {card_count} product card{'s' if card_count != 1 else ''}.")
        target = " ".join(str(part_number).casefold().split())
        exact_card = None
        observed_ids = []
        for index in range(card_count):
            candidate = cards.nth(index)
            product_id = " ".join((candidate.get_attribute("data-product-id") or "").casefold().split())
            if product_id:
                observed_ids.append(product_id)
            if product_id == target:
                exact_card = candidate
                break
        if exact_card is None:
            sample = ", ".join(observed_ids[:8]) or "none"
            self.activity(f"No exact data-product-id match for {part_number}. First returned IDs: {sample}.")
            return None

        self.activity(f"Exact match found: data-product-id='{part_number}'.")
        price_node = exact_card.locator("span.pricerPerQty, span.pricePerQty, [data-analytics-price]").first
        self.activity("Waiting up to 20 seconds for Cooper's price field to load inside the exact product card…")
        try:
            price_node.wait_for(state="attached", timeout=20000)
            raw_price = ""
            for _ in range(40):
                raw_price = (price_node.get_attribute("data-analytics-price") or "").strip()
                if raw_price:
                    break
                self.page.wait_for_timeout(500)
        except Exception as exc:
            raise RuntimeError(
                f"Exact part {part_number} appeared, but its price field did not load within 20 seconds. "
                f"URL: {self.page.url[:160]}"
            ) from exc
        if not raw_price:
            raise RuntimeError(f"Exact part {part_number} appeared, but data-analytics-price remained blank after 20 seconds.")

        uom_text = " ".join(exact_card.locator("small.priceUOM").all_text_contents()).strip()
        self.activity(f"Raw Cooper price field: {raw_price}; displayed unit: {uom_text or '(not supplied)'}.")
        result = self.parse_search_results(self.page.content(), part_number, requested_unit=requested_unit)
        if result is None:
            raise RuntimeError(
                f"The browser found exact card {part_number}, but the HTML parser could not read it. "
                f"URL: {self.page.url[:160]}"
            )
        self.activity(result["message"])
        self.activity(f"Part {part_number} is ready for preview; no Pricing Sheet value has been changed yet.")
        return result


class CooperPricingClient:
    BASE_URL = "https://www.cooper-electric.com"

    def __init__(self, username, password):
        self.username = username
        self.password = password
        self.client = httpx.Client(base_url=self.BASE_URL, follow_redirects=True, timeout=25, headers={"User-Agent":"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 Chrome/151 Safari/537.36","Accept-Language":"en-US,en;q=0.9"})

    def __enter__(self): return self
    def __exit__(self, *_): self.client.close()

    def login(self):
        page = self.client.get("/account/login"); page.raise_for_status()
        soup = BeautifulSoup(page.text, "html.parser")
        form = next((form for form in soup.find_all("form") if form.get("action", "").rstrip("/").endswith("/account/login") and form.find("input", {"name":"Password"})), None)
        if form is None: raise RuntimeError("Cooper changed its login page or blocked automated access.")
        data = {field.get("name"): field.get("value", "") for field in form.find_all("input") if field.get("name") and field.get("type") == "hidden"}
        data.update({"UserName":self.username,"Password":self.password,"Remember":"false"})
        response = self.client.post(form.get("action") or "/account/login", data=data); response.raise_for_status()
        result = BeautifulSoup(response.text, "html.parser"); text_content = result.get_text(" ", strip=True).casefold()
        still_login = result.find("input", {"name":"Password"}) is not None and result.find("input", {"name":"UserName"}) is not None
        if still_login or ("log out" not in text_content and "my account" not in text_content):
            raise RuntimeError("Cooper rejected the login. Re-enter the current username and password.")
        return True

    def fetch_price(self, part_number):
        response = self.client.get("/product/search", params={"q":part_number}); response.raise_for_status()
        soup = BeautifulSoup(response.text, "html.parser")
        target = " ".join(str(part_number).casefold().split())
        for card in soup.select("div.product.productCard"):
            part_text = ""
            for element in card.find_all(["small","div","span"]):
                candidate = element.get_text(" ", strip=True)
                if candidate.casefold().startswith("cooper electric part #:"):
                    part_text = candidate.split(":", 1)[1].strip(); break
            if " ".join(part_text.casefold().split()) != target: continue
            card_text = card.get_text(" ", strip=True)
            price_match = re.search(r"\$\s*([0-9][0-9,]*\.\d{2})\s*/", card_text)
            if not price_match: raise RuntimeError("Exact item found, but Cooper did not provide an account price.")
            heading = card.find(["h2","h3","h4"]) or card.select_one(".upper a") or card.find("a")
            return {"price":float(price_match.group(1).replace(",","")),"name":heading.get_text(" ", strip=True) if heading else part_text}
        return None


def get_labor_rate():
    """The company labor rate, read once per page (a list of services or quote lines asks for it on every row)."""
    if has_request_context() and "labor_rate" in g:
        return g.labor_rate
    rate = _read_labor_rate()
    if has_request_context():
        g.labor_rate = rate
    return rate


def _read_labor_rate():
    setting = db.session.get(CompanySetting, "labor_rate")
    try:
        return float(setting.value) if setting else 361.90
    except (TypeError, ValueError):
        return 361.90


DEFAULT_DISPATCH_ADDRESS = "1385 Old Reading Road, Paxinos, PA 17860"


def get_dispatch_address():
    setting = db.session.get(CompanySetting, "dispatch_address")
    return (setting.value.strip() if setting and setting.value.strip() else DEFAULT_DISPATCH_ADDRESS)


DEFAULT_QUOTE_TAX = 6.0          # Pennsylvania's sales tax, folded into every price a client sees on a quote


def quote_tax_rate():
    """The tax % folded into client prices on quotes (Settings -> Quote pricing), 0 to 20."""
    return max(0.0, min(20.0, get_numeric_setting("quote_tax_rate", DEFAULT_QUOTE_TAX)))


def get_numeric_setting(key, default):
    setting = db.session.get(CompanySetting, key)
    try:
        return float(setting.value) if setting else default
    except (TypeError, ValueError):
        return default


def geocode_us_address(address):
    response = httpx.get(
        "https://geocoding.geo.census.gov/geocoder/locations/onelineaddress",
        params={"address":address, "benchmark":"Public_AR_Current", "format":"json"},
        headers={"User-Agent":"PowerHouseFlow/1.0 (office@powerhouse-pa.com)"},
        timeout=25,
    )
    response.raise_for_status()
    matches = response.json().get("result", {}).get("addressMatches", [])
    if not matches:
        raise RuntimeError(f'The free Census geocoder could not locate "{address}". Enter a manual one-way time on the job.')
    coordinates = matches[0].get("coordinates", {})
    return float(coordinates["y"]), float(coordinates["x"])


def calculate_estimated_drive_time(destination):
    origin_lat, origin_lon = geocode_us_address(get_dispatch_address())
    destination_lat, destination_lon = geocode_us_address(destination)
    lat1, lat2 = math.radians(origin_lat), math.radians(destination_lat)
    delta_lat = math.radians(destination_lat - origin_lat)
    delta_lon = math.radians(destination_lon - origin_lon)
    haversine = math.sin(delta_lat / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin(delta_lon / 2) ** 2
    haversine = min(max(haversine, 0), 1)
    straight_miles = 3958.7613 * 2 * math.atan2(math.sqrt(haversine), math.sqrt(1 - haversine))
    road_factor = max(get_numeric_setting("travel_road_factor", 1.25), 1)
    average_speed = max(get_numeric_setting("travel_average_speed", 45), 1)
    estimated_road_miles = straight_miles * road_factor
    return (estimated_road_miles / average_speed) * 60, estimated_road_miles


def to_local(when):
    """A UTC time (as stored) in Pennsylvania's time."""
    try:
        from zoneinfo import ZoneInfo
        return when.replace(tzinfo=timezone.utc).astimezone(ZoneInfo("America/New_York")).replace(tzinfo=None)
    except Exception:  # noqa: BLE001
        return when


DRIVE_RETRY_HOURS = 6          # a drive-time lookup that failed is tried again after this (or at once with force)


def refresh_job_drive_time(job, force=False):
    if not job.job_address:
        raise RuntimeError("The job requires a complete work address before drive time can be calculated.")
    if job.drive_minutes_override is not None:
        job.drive_minutes = job.drive_minutes_override; job.drive_error = ""; job.drive_checked_at = datetime.utcnow()
        return job.drive_minutes
    if not force and job.drive_minutes is not None and job.drive_checked_at and job.drive_checked_at > datetime.utcnow() - timedelta(days=30):
        return job.drive_minutes
    if (not force and job.drive_minutes is None and job.drive_error and job.drive_checked_at
            and job.drive_checked_at > datetime.utcnow() - timedelta(hours=DRIVE_RETRY_HOURS)):
        raise RuntimeError(job.drive_error)          # it failed a moment ago: say so without asking the map service again
    try:
        job.drive_minutes, job.drive_distance_miles = calculate_estimated_drive_time(job.job_address)
        job.drive_checked_at = datetime.utcnow(); job.drive_error = ""
    except Exception as exc:
        job.drive_minutes = None; job.drive_distance_miles = None; job.drive_checked_at = datetime.utcnow()
        job.drive_error = " ".join(str(exc).split())[:255]
        raise
    return job.drive_minutes


def refresh_quote_travel(quote, force=False):
    minutes = refresh_job_drive_time(quote.job, force=force)
    quote.travel_minutes_snapshot = minutes
    quote.travel_origin_snapshot = get_dispatch_address()
    quote.travel_destination_snapshot = quote.job.job_address
    quote.travel_method_snapshot = "manual" if quote.job.drive_minutes_override is not None else "estimated"
    if quote.kind == "commercial":           # the rate sheet's flat fee per dispatch, by distance (none past its last band: a custom quote)
        quote.travel_cost_snapshot = commercial_travel_fee(quote.job.drive_distance_miles) or 0
    else:
        quote.travel_cost_snapshot = (minutes / 60) * get_labor_rate() if minutes > 60 else 0
    return quote.travel_cost_snapshot


def set_company_setting(key, value):
    if key == "labor_rate" and has_request_context():
        g.pop("labor_rate", None)                  # the page's remembered rate starts over
    setting = db.session.get(CompanySetting, key) or CompanySetting(key=key)
    setting.value = str(value)
    db.session.add(setting)
    db.session.commit()


def extract_reference_text(path, extension):
    if extension == ".pdf":
        from pypdf import PdfReader
        text_content = "\n".join((page.extract_text() or "") for page in PdfReader(path).pages)
    else:
        with open(path, "r", encoding="utf-8", errors="replace") as reference_file:
            text_content = reference_file.read()
    return text_content.strip()[:80000]


def build_agent_context(agent):
    if agent is None:
        return ""
    sections = [f"AGENT IDENTITY — {agent.name} ({agent.role}):\n{agent.identity}"]
    if agent.prompt:
        sections.append(f"EDITABLE AI PROMPT:\n{agent.prompt}")
    for entry in agent.knowledge_entries:
        if entry.active:
            sections.append(f"KNOWLEDGE — {entry.category} / {entry.title}:\n{entry.content}")
    for reference in agent.reference_files:
        if reference.extracted_text:
            sections.append(f"REFERENCE FILE — {reference.original_name}:\n{reference.extracted_text}")
    return "\n\n".join(sections)[:120000]


def generate_labor_proposals(mike, reference):
    # the items the reference talks about (sharing its words; confirmed first), never the whole sheet
    items = relevant_price_items([reference.extracted_text[:60000]], limit=1500, include_unconfirmed=False, words_max=200)
    catalog = [{"id": item.id, "name": item.name, "unit": item.unit, "current_labor_hours_per_unit": item.labor_hours_per_unit} for item in items]
    schema = {"type":"object","properties":{"proposals":{"type":"array","items":{"type":"object","properties":{"price_item_id":{"type":"integer"},"proposed_hours":{"type":"number","minimum":0},"confidence":{"type":"string","enum":["low","medium","high"]},"rationale":{"type":"string"},"source_excerpt":{"type":"string"}},"required":["price_item_id","proposed_hours","confidence","rationale","source_excerpt"],"additionalProperties":False}}},"required":["proposals"],"additionalProperties":False}
    instructions = f"""You are Mike, Power House Electrical Solutions' labor-estimating specialist.
{build_agent_context(mike)}

Analyze only the supplied labor reference and match supported labor units to exact Pricing Sheet IDs. Propose hours per the item's stored unit. Prioritize items with zero labor, but recommend a correction to a nonzero value when the reference clearly supports it. Do not invent a conversion, productivity rate, or catalog match. source_excerpt must be a short verbatim excerpt from the reference supporting the recommendation. Return only supported proposals; an empty list is valid.

PRICING SHEET:
{json.dumps(catalog)}
"""
    response = OpenAI().responses.create(model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"), instructions=cap_instructions(instructions), input=f"REFERENCE FILE — {reference.original_name}:\n{reference.extracted_text}"[:900000], text={"format":{"type":"json_schema","name":"labor_rate_proposals","schema":schema,"strict":True}})
    result = json.loads(response.output_text)
    lookup = {item.id:item for item in items}; reference_key = " ".join(reference.extracted_text.split()).casefold()
    batch = LaborProposalBatch(reference_file=reference, created_by=current_user)
    db.session.add(batch)
    seen = set()
    for proposal in result.get("proposals", []):
        item = lookup.get(proposal.get("price_item_id")); excerpt = " ".join(str(proposal.get("source_excerpt", "")).split())
        if item is None or item.id in seen or not excerpt or excerpt.casefold() not in reference_key:
            continue
        hours = float(proposal.get("proposed_hours", -1))
        if hours < 0 or hours > 1000:
            continue
        seen.add(item.id)
        batch.lines.append(LaborProposalLine(price_item=item, item_name=item.name, unit=item.unit, current_hours=item.labor_hours_per_unit, proposed_hours=hours, confidence=proposal.get("confidence", "medium"), rationale=str(proposal.get("rationale", "")).strip(), source_excerpt=excerpt))
    return batch


def ask_mike_labor_question(mike, question):
    # the Pricing Sheet labor that matters to this question (items sharing its words, then other items with a labor time),
    # never the whole sheet: with Cooper's catalog on it that is tens of megabytes, far over what a request may carry
    related = relevant_price_items([question], limit=250, include_unconfirmed=True)
    timed = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.labor_hours_per_unit > 0, PriceItem.category != UNCONFIRMED).order_by(PriceItem.name).limit(250).all()
    catalog = [{"name": item.name, "unit": item.unit, "labor_hours_per_unit": item.labor_hours_per_unit} for item in dict.fromkeys(related + timed)]
    services = [{"name":service.name,"example_quantity":service.example_quantity,"labor_hours":service.labor_hours} for service in Service.query.order_by(Service.name).all()]
    instructions = f"""You are Mike, Power House Electrical Solutions' labor-time advisor.
{build_agent_context(mike)}

Answer the electrician's labor question using the uploaded references, then existing Pricing Sheet labor, then Service labor—in that order. Explain assumptions such as access, wall type, crew size, setup, and distance. Distinguish reference-backed facts from your inference. If the references do not support a reliable answer, say what is missing and give a clearly labeled planning range only when reasonable. Never change a Pricing Sheet item from chat and never discuss material selling prices.

PRICING SHEET LABOR (the items related to the question, and others with a labor time): {json.dumps(catalog)}
SERVICE LABOR: {json.dumps(services)}
"""
    caden_beat()
    response = OpenAI(max_retries=0).responses.create(model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"), instructions=cap_instructions(instructions), input=question, timeout=90)
    return response.output_text.strip()


def format_duration(seconds):
    seconds = max(int(seconds or 0), 0)
    hours, remainder = divmod(seconds, 3600)
    minutes, secs = divmod(remainder, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}"


app.jinja_env.filters["duration"] = format_duration
app.jinja_env.filters["local"] = lambda when: to_local(when) if when else when      # a stored UTC time in Pennsylvania's time


def build_training_context(training):
    parts = [f"TRAINING: {training.title}", f"Provider: {training.provider}", f"Category: {training.category}", f"Date: {training.training_date or 'Not specified'}", f"Attendees: {training.attendees}", f"DESCRIPTION:\n{training.description}", f"ONGOING NOTES:\n{training.notes}"]
    for reference in training.files:
        if reference.extracted_text:
            parts.append(f"REFERENCE — {reference.original_name}:\n{reference.extracted_text}")
        elif reference.is_image:
            parts.append(f"PHOTO ATTACHED — {reference.original_name} (no written caption supplied)")
    return "\n\n".join(parts)[:120000]


def ask_darwin(training, request_text):
    if OpenAI is None:
        raise RuntimeError("The OpenAI Python package is not installed.")
    if not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("The OpenAI API key is not configured.")
    darwin = AiAgent.query.filter(db.func.lower(AiAgent.name) == "darwin", AiAgent.active.is_(True)).first()
    instructions = f"""You are Darwin, Power House Electrical Solutions' training and learning agent.
{build_agent_context(darwin)}
Answer only from the supplied training record and clearly label anything that is an inference. Do not invent code requirements, manufacturer instructions, certifications, or safety claims. Use practical, plain language for electricians and office staff.

{build_training_context(training)}"""
    recent = [{"role": message.role, "content": message.content} for message in training.messages[-10:]]
    if not recent or recent[-1]["role"] != "user" or recent[-1]["content"] != request_text:
        recent.append({"role": "user", "content": request_text})
    image_content = [{"type": "input_text", "text": request_text}]
    for reference in [file for file in training.files if file.is_image][:5]:
        path = os.path.join(basedir, "static", "uploads", "training", str(training.id), reference.stored_name)
        if os.path.isfile(path):
            with open(path, "rb") as image_file:
                encoded = base64.b64encode(image_file.read()).decode("ascii")
            image_content.append({"type": "input_image", "image_url": f"data:{reference.mime_type};base64,{encoded}"})
    if len(image_content) > 1:
        recent[-1] = {"role": "user", "content": image_content}
    response = OpenAI().responses.create(model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"), instructions=instructions, input=recent)
    return response.output_text.strip()


def build_brendon_response(user_message):
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("The OpenAI API is not configured.")
    brendon = AiAgent.query.filter(db.func.lower(AiAgent.name) == "brendon", AiAgent.active.is_(True)).first()
    users = [user.username for user in User.query.order_by(User.username).all()]
    task_data = [{"task_id": task.id, "title": task.title, "description": task.description, "category": task.category, "status": task.status, "priority": task.priority, "assigned_to": task.assigned_user.username if task.assigned_user else None, "due_date": task.due_date.isoformat() if task.due_date else None} for task in WorkTask.query.filter(WorkTask.status != "completed").order_by(WorkTask.id).all()]
    instructions = f"""You are Brendon, Power House Electrical Solutions' tasking agent.
{build_agent_context(brendon)}
Translate plain-language work updates into safe task actions. You may create tasks or update/complete tasks from ACTIVE_TASKS. Never delete tasks. For an existing task use only an exact task_id supplied below. Assign only an exact username from USERS. If the person, task, due date, or intended action is ambiguous, return no action and ask one concise question. Do not claim an action happened unless you include it in actions.

USERS: {json.dumps(users)}
ACTIVE_TASKS: {json.dumps(task_data)}"""
    schema = {"type":"object","properties":{"message":{"type":"string"},"actions":{"type":"array","items":{"type":"object","properties":{"action":{"type":"string","enum":["create","update","complete"]},"task_id":{"type":["integer","null"]},"title":{"type":["string","null"]},"description":{"type":["string","null"]},"category":{"type":["string","null"]},"priority":{"type":["string","null"],"enum":["low","normal","high","urgent",None]},"assigned_to":{"type":["string","null"]},"due_date":{"type":["string","null"]}},"required":["action","task_id","title","description","category","priority","assigned_to","due_date"],"additionalProperties":False}}},"required":["message","actions"],"additionalProperties":False}
    history = [{"role": item.role, "content": item.content} for item in TaskAgentMessage.query.filter_by(user_id=current_user.id).order_by(TaskAgentMessage.created_at.desc()).limit(12).all()[::-1]]
    response = OpenAI().responses.create(model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"), instructions=instructions, input=history, text={"format":{"type":"json_schema","name":"brendon_task_actions","schema":schema,"strict":True}})
    return json.loads(response.output_text)


def apply_brendon_actions(actions):
    results = []
    user_lookup = {user.username.casefold(): user for user in User.query.all()}
    for action in actions[:10]:
        kind = action.get("action")
        assigned_name = (action.get("assigned_to") or "").strip()
        assigned_user = user_lookup.get(assigned_name.casefold()) if assigned_name else None
        if assigned_name and assigned_user is None:
            results.append(f'Skipped an action because "{assigned_name}" is not an exact user.'); continue
        due_date = None
        if action.get("due_date"):
            try: due_date = date.fromisoformat(action["due_date"])
            except ValueError:
                results.append("Skipped an action because its due date was invalid."); continue
        if kind == "create":
            title = (action.get("title") or "").strip()
            if not title: continue
            task = WorkTask(title=title, description=(action.get("description") or "").strip(), category=(action.get("category") or "General").strip(), priority=action.get("priority") or "normal", assigned_user=assigned_user, due_date=due_date, created_by=current_user)
            db.session.add(task); db.session.flush(); results.append(f'Created task #{task.id}: {task.title}' + (f' for {assigned_user.username}' if assigned_user else ''))
        else:
            task = db.session.get(WorkTask, action.get("task_id")) if isinstance(action.get("task_id"), int) else None
            if task is None:
                results.append("Skipped an update because the task could not be matched."); continue
            if kind == "complete":
                task.status = "completed"; task.completed_at = datetime.utcnow(); results.append(f'Completed task #{task.id}: {task.title}')
            elif kind == "update":
                if action.get("title"): task.title = action["title"].strip()
                if action.get("description") is not None: task.description = action["description"].strip()
                if action.get("category"): task.category = action["category"].strip()
                if action.get("priority"): task.priority = action["priority"]
                if assigned_name: task.assigned_user = assigned_user
                if action.get("due_date") is not None: task.due_date = due_date
                results.append(f'Updated task #{task.id}: {task.title}')
    db.session.commit()
    return results


def validate_ai_option_progression(options, expected_tiers=None):
    expected_tiers = expected_tiers or QUOTE_TIERS
    if len(options) != len(expected_tiers) or [option.get("tier") for option in options] != expected_tiers:
        raise ValueError(f'The quote must contain exactly {len(expected_tiers)} options in this order: {", ".join(expected_tiers)}.')
    previous_signature = None
    previous_copy = None
    for option in options:
        source_signature = (
            tuple(sorted(("service", row.get("service_id"), round(float(row.get("multiplier", 0)), 4)) for row in option.get("services", []))),
            tuple(sorted(("item", row.get("price_item_id"), round(float(row.get("quantity", 0)), 4)) for row in option.get("items", []))),
            tuple(sorted(("direct", canonical_item_name(row.get("name", "")), round(float(row.get("quantity", 0)), 4), round(float(row.get("material_unit_price", 0)), 4), round(float(row.get("labor_hours_per_unit", 0)), 4)) for row in option.get("direct_priced_items", []))),
            tuple(sorted((normalize_item_name(entry[0]), round(entry[1], 4)) for entry in (_missing_entry(value) for value in option.get("missing_services", [])) if entry[0])),
        )
        copy_signature = (normalize_item_name(option.get("title", "")), tuple(normalize_item_name(item) for item in option.get("bullets", [])))
        if previous_signature is not None and source_signature == previous_signature:
            raise ValueError(f'{option.get("tier", "A higher tier")} duplicates the priced scope of the tier below it.')
        if previous_copy is not None and copy_signature == previous_copy:
            raise ValueError(f'{option.get("tier", "A higher tier")} duplicates the wording of the tier below it.')
        previous_signature = source_signature
        previous_copy = copy_signature


# ---------------- Caden, rebuilt (1.43.0) ----------------
# A quote is worked out the way an estimator works one out, in steps, each with the right tool:
#   1. SCOPE: a master-electrician pass reads the request, the site visit, the lighting layout and generator work and lists every
#      part each tier needs, with its spec (wiring method for the location, wire size for the breaker, the connector at every
#      box, boxes, covers, breakers, permit), using ELECTRICAL_KNOWLEDGE. No prices, no catalog: what the job needs.
#   2. MATCH: the app looks every part up on the Pricing Sheet (sheet_matches) and in the Services, so Caden picks from the
#      few items that could be it instead of searching a dump of the whole sheet.
#   3. PRICE: Caden builds the options from the scope and those matches (the quote plan, as before: every price from the sheet).
#   4. WORDING: every client line is checked; anything that reads wrong is rewritten by the model, never by a regex.
#   5. LABOR: Mike suggests a time for every item with 0 hr (shown on the draft to accept or edit; saved on the Pricing Sheet).
# Every step degrades: a step that fails or answers in an unexpected shape is skipped and the quote is still built.
ELECTRICAL_KNOWLEDGE = """ELECTRICAL ESTIMATING KNOWLEDGE (Pennsylvania residential and light commercial, NEC 2017/2020 as adopted; the
inspector and the site always win, and you state what you assumed):
WIRING METHOD — pick it from where the cable runs, and say why:
- NM-B (Romex): dwellings, dry interior locations, concealed in walls/ceilings/attics, or protected where exposed. Never in wet
  or damp locations, never outdoors, never buried, never in conduit outdoors; not in commercial buildings where the building type
  or the job calls for MC/EMT. Garages and unfinished basements: NM-B is allowed where protected from damage; where it runs exposed
  below 8 ft or along a wall subject to damage use MC or conduit.
- MC cable: commercial and multifamily, exposed runs, where the customer or building requires it, inside steel studs. Uses MC
  connectors (anti-short bushings) at every box.
- UF-B: outdoor and direct burial (24 in deep; 12 in for a residential 120 V circuit of 20 A or less with GFCI protection),
  feeding post lights, landscape and outdoor receptacles; sunlight-resistant where exposed. Watertight connectors and
  weatherproof boxes.
- THHN/THWN-2 in conduit (EMT inside/dry, PVC Schedule 40/80 outdoors and underground, liquid-tight at equipment): exposed
  commercial, outdoor surface runs, service and feeder work. Count the wire (each conductor) AND the conduit, couplings, connectors,
  straps, LB/fittings.
- Landscape low-voltage lighting: transformer on a GFCI receptacle, 12/2 or 10/2 low-voltage landscape cable.
WIRE SIZE (copper) by breaker: 15 A = 14 AWG, 20 A = 12 AWG, 30 A = 10, 40 A = 8, 50 A = 6, 60 A = 6 (THHN at 75 C) or 4.
  2-wire (/2) for a simple circuit; /3 for 3-way travellers, 240 V with a neutral (ranges, dryers, some EV/generator), and
  multi-wire circuits. Long runs (over ~100 ft) go up a size for voltage drop.
WHAT EVERY DEVICE NEEDS (always list them, they are real parts with real labor):
- Every light: the fixture, a box (an integrated junction box on wafer/canless lights; otherwise a fan/fixture-rated or
  old-work ceiling box), a cable connector at each cable entry into a metal box or wafer junction box ("Romex connector",
  3/8 in NM connector; MC connector for MC; watertight for UF), wire connectors (wire nuts or lever nuts), and the cable between it,
  the next light and the switch.
- Every switch or dimmer: a switch box (old-work in finished walls), the device (LED-compatible dimmer for dimmable LED),
  a cover plate, and the switch leg. Two entrances = 3-way pair (two 3-way switches, /3 cable between them). Smart switches need
  a neutral in the box.
- Every receptacle: box, device (tamper-resistant in dwellings; GFCI where required: bathrooms, kitchen counters, within 6 ft of
  a sink, garages, outdoors, unfinished basements, laundry, crawl spaces; weather-resistant plus an in-use cover outdoors), plate.
- A new circuit: a breaker that matches the panel's brand and type, AFCI (or dual-function) protection for new or extended
  circuits in kitchens, living areas, bedrooms, hallways, laundry and similar rooms, GFCI where listed above; the home run to the panel.
- Ceiling fans: fan-rated box (brace for old work), fan, separate fan/light control when asked.
- Outdoor work: weatherproof boxes and covers, in-use covers on receptacles, UF or conduit, burial depth, photocell/motion where
  it fits; trenching when underground.
- Anything in a finished wall or ceiling: old-work boxes, fishing time; say if attic or basement access is assumed and whether
  drywall patching is or is not included.
- Permit and inspection when the work requires one (new circuits, service, generators, EV chargers, panel work).
LIGHTING LAYOUTS: the app works out the light count and the cable footage from the room; use them. A lighting job is a rewiring
job: the lights, a cable connector per light, the cable (method from the location), the switch(es)/dimmer(s), boxes, and the
breaker/circuit when a new circuit is needed.
NEVER invent a price or a labor time; quantities are real counts (each connector, each foot of cable)."""


DEFAULT_QUOTE_MODEL = "gpt-5"


def quote_model_choice():
    """(model, where it is set): picked on Settings -> AI models, else the server's OPENAI_QUOTE_MODEL, else the default."""
    row = db.session.get(CompanySetting, "quote_model")
    if row and row.value.strip():
        return row.value.strip(), "Settings"
    if os.environ.get("OPENAI_QUOTE_MODEL"):
        return os.environ["OPENAI_QUOTE_MODEL"], "the server (OPENAI_QUOTE_MODEL)"
    return DEFAULT_QUOTE_MODEL, "the default"


def quote_model():
    """The model that builds quotes (a full reasoning model: quotes are worth thinking about); when the account does not
    have it, every call falls back to OPENAI_MODEL by itself (ask_quote_model)."""
    return quote_model_choice()[0]


MODEL_USED = {}
QUOTE_STEPS = []           # the last build's AI calls: [{step, model, seconds, ok, said}]
STEP_NAMES = {"powerhouse_job_scope": "Parts list (scope)", "powerhouse_quote_plan": "Pricing the options", "powerhouse_peer_review": "Caleb's peer review",
              "powerhouse_client_wording": "Wording check", "labor_suggestions": "Mike's labor times", "powerhouse_bid_review": "Reading bid documents"}


def note_model_used(model, wanted, response=None, refused=""):
    """Remember which model actually answered the last quote step, and what refused before it (Settings -> AI models shows
    it). Only in memory: nothing may write to the database while Caden waits on the AI, or every page that saves waits for
    him (SQLite has one writer)."""
    used = getattr(response, "model", None)
    MODEL_USED.clear()
    MODEL_USED.update({"model": str(used if isinstance(used, str) and used else model), "wanted": wanted, "fell_back": model != wanted,
                       "refused": refused, "at": datetime.utcnow().isoformat(timespec="minutes"), "steps": list(QUOTE_STEPS)})


def save_model_used():
    """Write the last model that answered (after a build, with its results). Never commits."""
    if MODEL_USED:
        row = db.session.get(CompanySetting, "quote_model_used") or CompanySetting(key="quote_model_used")
        row.value = json.dumps(MODEL_USED)
        db.session.add(row)


def account_models():
    """The models this OpenAI account can use, newest-looking first ([] when it cannot be asked)."""
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        return []
    try:
        names = [m.id for m in OpenAI().models.list()]
    except Exception:  # noqa: BLE001
        return []
    keep = [n for n in names if re.match(r"^(gpt-|o\d)", n) and not re.search(r"audio|realtime|tts|transcribe|image|search|embedding|instruct|vision|codex", n)]
    return sorted(set(keep), reverse=True)


SCHEMA_LIMIT_KEYS = {"minItems", "maxItems", "minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "minLength", "maxLength",
                     "pattern", "format", "multipleOf", "uniqueItems", "minProperties", "maxProperties"}


def portable_schema(schema):
    """The answer format with only what every model's strict mode accepts (types, properties, required, enum): limits such
    as "more than 0" or "at least 2 bullets" are dropped, because newer models refuse some of them. The app checks those
    itself after the answer comes back (quantities, tiers, bullets)."""
    if isinstance(schema, dict):
        return {k: portable_schema(v) for k, v in schema.items() if k not in SCHEMA_LIMIT_KEYS}
    if isinstance(schema, list):
        return [portable_schema(v) for v in schema]
    return schema


def _portable(args):
    fmt = (args.get("text") or {}).get("format") or {}
    if isinstance(fmt.get("schema"), dict):
        args = dict(args, text=dict(args["text"], format=dict(fmt, schema=portable_schema(fmt["schema"]))))
    return args


def _too_big(error):
    words = str(error).lower()
    return any(w in words for w in ("context length", "context_length", "maximum context", "too many tokens", "too long", "context window"))


def _refusal_words(error):
    """OpenAI's own words for a refused request, short and without a key in them."""
    words = " ".join(str(getattr(error, "message", None) or error).split())
    return re.sub(r"sk-[A-Za-z0-9_-]+", "[API key hidden]", words)[:300]


# A quote should take 3 minutes or less. Each step thinks at "low" (OPENAI_QUOTE_EFFORT changes it), has its own time limit
# (a step that runs over is dropped or answered by the next try, never retried silently by the SDK), and the optional
# steps (Caleb's review, the wording check) are skipped when the build is already past its budget.
QUOTE_BUDGET_SECONDS = 170
STEP_TIMEOUTS = {"powerhouse_job_scope": 75, "powerhouse_quote_plan": 60, "powerhouse_peer_review": 50, "powerhouse_client_wording": 40,
                 "labor_suggestions": 45, "powerhouse_observations": 45, "powerhouse_beautify": 45}
BUILD_STARTED = [0.0]


def quote_seconds():
    """How long the current build has been running."""
    return time.monotonic() - BUILD_STARTED[0] if BUILD_STARTED[0] else 0.0


def ask_quote_model(client, **args):
    """One call to the quote model. Tries, in order: the chosen model with reasoning; the chosen model without the reasoning
    setting (some models take other values); then OPENAI_MODEL. Every try sends the portable answer format. A request too big
    for the model is raised at once (the caller has its own way out). Remembers what refused and why (Settings -> AI models)."""
    wanted = quote_model()
    fallback = os.environ.get("OPENAI_MODEL", "gpt-5-mini")
    args = _portable(args)
    limit = STEP_TIMEOUTS.get(((args.get("text") or {}).get("format") or {}).get("name"))
    if limit and "timeout" not in args:
        args = dict(args, timeout=limit)
    tries = [dict(args, model=wanted, reasoning={"effort": os.environ.get("OPENAI_QUOTE_EFFORT", "low")}), dict(args, model=wanted)]
    if fallback != wanted:
        tries.append(dict(args, model=fallback))
    last, refused = None, ""
    step = STEP_NAMES.get(((args.get("text") or {}).get("format") or {}).get("name"), "Other")
    skip_model = None
    for attempt in tries:
        if skip_model and attempt["model"] == skip_model:
            continue
        started = time.monotonic()
        caden_beat()
        try:
            response = client.responses.create(**attempt)
            QUOTE_STEPS.append({"step": step, "model": attempt["model"], "seconds": round(time.monotonic() - started), "ok": True, "said": ""})
            note_model_used(attempt["model"], wanted, response, refused)
            return response
        except Exception as error:  # noqa: BLE001
            QUOTE_STEPS.append({"step": step, "model": attempt["model"], "seconds": round(time.monotonic() - started), "ok": False,
                                "said": f"{error.__class__.__name__}: {_refusal_words(error)[:200]}"})
            MODEL_USED["steps"] = list(QUOTE_STEPS)
            name = error.__class__.__name__
            if _too_big(error) or name in ("AuthenticationError", "RateLimitError", "APIConnectionError"):
                raise                          # the same on every model: no point trying another
            if name == "APITimeoutError":       # too slow: the faster model next, never the same one again
                caden_stage(f"{attempt['model']} was too slow; trying {fallback}")
                skip_model = attempt["model"]
            if not refused:
                refused = f"{attempt['model']}{' (with reasoning)' if 'reasoning' in attempt else ''} refused: {_refusal_words(error)}"
            app.logger.warning("Quote model try failed (%s): %s", attempt["model"], _refusal_words(error))
            last = error
    raise last


def _json_or_none(response):
    try:
        value = json.loads(getattr(response, "output_text", "") or "")
        return value if isinstance(value, dict) else None
    except (TypeError, ValueError):
        return None


SCOPE_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["site", "assumptions", "tiers"], "properties": {
    "site": {"type": "string"},
    "assumptions": {"type": "array", "items": {"type": "string"}},
    "tiers": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["tier", "intent", "components"], "properties": {
        "tier": {"type": "string"}, "intent": {"type": "string"},
        "components": {"type": "array", "items": {"type": "object", "additionalProperties": False,
                                                  "required": ["name", "spec", "quantity", "unit", "why", "search"], "properties": {
            "name": {"type": "string"}, "spec": {"type": "string"}, "quantity": {"type": "number"},
            "unit": {"type": "string", "enum": ["ea", "ft", "roll", "box", "lb", "job"]}, "why": {"type": "string"}, "search": {"type": "string"}}}}}}}}}


QUOTE_INSTRUCTIONS_MAX = 900_000          # characters; OpenAI refuses instructions over 1,048,576
PRICE_ROWS_LIMIT = 300
SCOPE_WHY = []


def relevant_price_items(texts, limit=PRICE_ROWS_LIMIT, include_unconfirmed=False, words_max=40):
    """Pricing Sheet items (confirmed; Unconfirmed too when asked) whose names share words with the job and the conversation,
    most shared first, in one query (with their supplier part numbers), at most `limit`. Never the whole sheet."""
    stop = SCOPE_FILLER | MATCH_WORD_FILLER | {"add", "please", "need", "needs", "want", "wants", "with", "from", "this", "that", "they",
                                                "quote", "job", "client", "customer", "home", "house", "would", "like", "also", "some", "all"}
    words = []
    for word in re.findall(r"[a-z0-9/]{3,}", " ".join(t or "" for t in texts).lower()):
        word = word[:-1] if len(word) > 4 and word.endswith("s") and not word.endswith("ss") else word
        if word not in stop and word not in words:
            words.append(word)
    words = words[:words_max]
    if not words:
        return []
    hits = sum(db.case((PriceItem.name.ilike(f"%{w}%"), 1), else_=0) for w in words)
    query = PriceItem.query.options(db.selectinload(PriceItem.supplier_parts)).filter(
        PriceItem.active.is_(True), PriceItem.price > 0, db.or_(*[PriceItem.name.ilike(f"%{w}%") for w in words]))
    if not include_unconfirmed:
        query = query.filter(PriceItem.category != UNCONFIRMED)
    return query.order_by(PriceItem.category == UNCONFIRMED, hits.desc(), PriceItem.name).limit(limit).all()


def cap_instructions(text):
    """Any AI request's instructions, cut to fit OpenAI's limit (a last guard; callers send only what matters)."""
    text = str(text or "")
    if len(text) > QUOTE_INSTRUCTIONS_MAX:
        app.logger.warning("AI instructions cut from %d to %d characters", len(text), QUOTE_INSTRUCTIONS_MAX)
        return text[:QUOTE_INSTRUCTIONS_MAX]
    return text


def fit_instructions(instructions, price_rows, services):
    """Keep a request under OpenAI's size limit: fewer Pricing Sheet rows first (the best matches are first), then the
    Services without their parts lists. Returns the instructions to send."""
    if len(instructions) <= QUOTE_INSTRUCTIONS_MAX:
        return instructions
    sent = json.dumps(price_rows)
    rows = list(price_rows)
    while len(instructions) > QUOTE_INSTRUCTIONS_MAX and len(rows) > 20:
        rows = rows[: len(rows) // 2]
        smaller = json.dumps(rows)
        instructions = instructions.replace(sent, smaller); sent = smaller
    if len(instructions) > QUOTE_INSTRUCTIONS_MAX:
        slim = [{k: v for k, v in s.items() if k != "materials"} for s in services]
        instructions = instructions.replace(json.dumps(services), json.dumps(slim))
    if len(instructions) > QUOTE_INSTRUCTIONS_MAX:
        instructions = instructions[:QUOTE_INSTRUCTIONS_MAX]
    app.logger.warning("Quote instructions were trimmed to fit (%d Pricing Sheet rows kept)", len(rows))
    return instructions


def plan_job_scope(client, context_text, conversation, tiers):
    """Step 1: every part each tier needs, as a master electrician lists it. None when the step fails or answers oddly
    (SCOPE_WHY says why)."""
    SCOPE_WHY.clear()
    instructions = f"""You are the estimating electrician on Power House Electrical Solutions' quoting team. Before anything is priced,
work out the COMPLETE scope of this job for each tier: every part an electrician would load on the truck, with its spec and
quantity, and why it is needed. Think about where every cable runs (dry/damp/wet, interior/exterior/underground, finished or open
walls, residential or commercial) and choose the wiring method and size from that. Include the small parts (connectors, boxes,
wire nuts, plates, covers, breakers) as their own components. Do not price anything and do not name catalog IDs.
Tiers in order: {json.dumps(tiers)}. Lower tiers are complete and safe; higher tiers add value (better fixtures, more
protection, more convenience). Write each tier's intent in one sentence.
For each component: name (what it is), spec (size, type, rating, the way a supply house would sell it), quantity and unit (real
counts: every connector, every foot of cable), why (one short reason, with the location or code reason), search (2 to 5 words to
find it on a price sheet, for example "14/2 NM-B", "3/8 NM connector", "6in LED wafer", "single pole LED dimmer").
site: one sentence describing the location and wiring conditions you assumed. assumptions: anything you assumed.

{ELECTRICAL_KNOWLEDGE}

{context_text}"""
    try:
        response = ask_quote_model(client, instructions=instructions, input=conversation,
                                   text={"format": {"type": "json_schema", "name": "powerhouse_job_scope", "schema": SCOPE_SCHEMA, "strict": True}})
    except Exception as error:  # noqa: BLE001
        app.logger.exception("Caden's scope step failed; building without it")
        SCOPE_WHY.append(f"{error.__class__.__name__}: {_refusal_words(error)[:160]}")
        return None
    scope = _json_or_none(response)
    if not scope or not isinstance(scope.get("tiers"), list) or not scope["tiers"] or not all(isinstance(t, dict) and isinstance(t.get("components"), list) for t in scope["tiers"]):
        SCOPE_WHY.append("its answer was not a parts list")
        return None
    return scope


def scope_candidates(scope, limit=5):
    """Step 2: each component of the scope looked up on the Pricing Sheet and in the Services: {search: [rows]} and the
    Pricing Sheet items found (so Caden is shown only what could be it)."""
    found, items, services = {}, {}, Service.query.all()
    for tier in scope.get("tiers", []):
        for part in tier.get("components", []):
            key = " ".join(str(part.get("search") or part.get("name") or "").split())[:80]
            if not key or key in found:
                continue
            rows = []
            for phrase in dict.fromkeys([key, str(part.get("spec") or "")[:120], str(part.get("name") or "")[:120]]):
                for score, item in sheet_matches(phrase, limit=limit) if phrase else []:
                    if item.id not in {r["price_item_id"] for r in rows if "price_item_id" in r}:
                        rows.append({"price_item_id": item.id, "name": item.name, "unit": item.unit, "material_unit_price": round(item.price, 2),
                                     "labor_hours_per_unit": round(item.labor_hours_per_unit, 4), "match": round(score, 2),
                                     **({"unconfirmed": True} if item.category == UNCONFIRMED else {})})
                        items[item.id] = item
            words = {w for w in _match_tokens(key + " " + str(part.get("name") or "")) if len(w) > 2 and w not in MATCH_WORD_FILLER}
            for service in services:
                have = {w for w in _match_tokens(service.name) if len(w) > 2}
                if words and len(words & have) >= max(1, min(2, len(words))):
                    rows.append({"service_id": service.id, "name": service.name, "example_quantity": service.example_quantity})
            found[key] = rows[: limit * 2]
    return found, items


WORDING_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["options"], "properties": {"options": {"type": "array", "items": {
    "type": "object", "additionalProperties": False, "required": ["tier", "title", "description", "bullets"], "properties": {
        "tier": {"type": "string"}, "title": {"type": "string"}, "description": {"type": "string"}, "bullets": {"type": "array", "items": {"type": "string"}}}}}}}


def client_wording_problems(options):
    """Every client-facing line of Caden's options that reads wrong: [(tier, field, text, why)]."""
    problems = []
    for option in options or []:
        lines = [("title", option.get("title", "")), ("description", option.get("description", ""))] + [("bullet", b) for b in option.get("bullets", [])]
        for field, text in lines:
            cleaned = professionalize_scope_bullet(text) if field == "bullet" else plain_terms(text)
            why = wording_problem(cleaned) or wording_problem(text)
            if why:
                problems.append((option.get("tier"), field, text, why))
    return problems


def review_client_wording(client, options):
    """Step 4: the client lines that read wrong are rewritten by the model (whole options, same meaning, same scope).
    Returns the options with their wording fixed, or as they were when the review fails."""
    problems = client_wording_problems(options)
    if not problems:
        return options
    instructions = """You are the proofreader for Power House Electrical Solutions' homeowner proposals. Rewrite only the wording of
these options so every title, description and bullet reads naturally to a homeowner: no doubled words, no dangling "of and",
no two verbs for one action, plain words instead of trade terms, one thing per bullet, 3 to 10 words, no period. Keep every
option's meaning, scope and order exactly; do not add or remove bullets. Lines that read wrong now: """ + json.dumps(
        [{"tier": t, "field": f, "text": x, "problem": w} for t, f, x, w in problems])
    try:
        response = ask_quote_model(client, instructions=instructions,
                                   input=json.dumps([{k: o.get(k) for k in ("tier", "title", "description", "bullets")} for o in options]),
                                   text={"format": {"type": "json_schema", "name": "powerhouse_client_wording", "schema": WORDING_SCHEMA, "strict": True}})
    except Exception:  # noqa: BLE001
        app.logger.exception("Caden's wording review failed")
        return options
    fixed = _json_or_none(response)
    rows = {row.get("tier"): row for row in (fixed or {}).get("options", []) if isinstance(row, dict)} if fixed else {}
    result = []
    for option in options:
        row = rows.get(option.get("tier"))
        if row and isinstance(row.get("bullets"), list) and len(row["bullets"]) == len(option.get("bullets", [])) and all(isinstance(b, str) and b.strip() for b in row["bullets"]):
            option = dict(option, title=row.get("title") or option.get("title"), description=row.get("description") or option.get("description"), bullets=row["bullets"])
        result.append(option)
    return result


REVIEW_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["approved", "summary", "findings"], "properties": {
    "approved": {"type": "boolean"}, "summary": {"type": "string"},
    "findings": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["tier", "severity", "problem", "fix"], "properties": {
        "tier": {"type": "string"}, "severity": {"type": "string", "enum": ["fix", "note"]}, "problem": {"type": "string"}, "fix": {"type": "string"}}}}}}
REVIEW_QUESTIONS = """Ask yourself what the owner would ask on reading it:
- Is everything the job needs there in every tier? A lighting job is a rewiring job: the cable (enough feet), a cable connector
  at every light and the switch box, boxes, wire connectors, switches/dimmers and plates, the breaker when it is a new circuit.
- Is the wiring method right for where it runs? NM-B (Romex) only in a home's dry interior; UF-B or wire in conduit outdoors,
  underground or in damp/wet places; MC or conduit in commercial work or exposed where it can be damaged. Wire size matches the breaker.
- Are the quantities real counts? Parts for every light or device follow the count (2 bulbs each on 12 lights is 24), cable in feet.
- Is anything priced twice, or a line that is really a summary of the scope?
- Does each higher tier really add something, and is every tier complete and safe on its own?
- Does each tier cost more than the one below it (estimated_total, materials plus labor)? The first tier is always the least and
  the last tier the most. If not, say which tier is out of order and what to change (a cheaper part below, an upgrade above).
- Does every client-facing line read naturally to a homeowner (no "installation of and install", no jargon, no doubled words)?
- Is any labor missing (a part with 0 hr that obviously takes time)? Name it so Mike can time it."""


def describe_draft(options):
    """Caden's options as the reviewer reads them: each tier's title, bullets and every priced line by name, quantity and unit."""
    items = {item.id: item for item in PriceItem.query.filter(PriceItem.id.in_(
        {row.get("price_item_id") for o in options for row in o.get("items", []) if isinstance(row, dict)} or {0})).all()}
    services = {s.id: s for s in Service.query.filter(Service.id.in_(
        {row.get("service_id") for o in options for row in o.get("services", []) if isinstance(row, dict)} or {0})).all()}
    rows = []
    for option in options:
        lines = []
        for row in option.get("services", []):
            service = services.get(row.get("service_id"))
            lines.append(f"{row.get('multiplier')} x service: {service.name if service else 'unknown service'}"
                         + (f" (covers {service.example_quantity}; includes {', '.join(i.current_name for i in service.items)[:300]})" if service else ""))
        for row in option.get("items", []):
            item = items.get(row.get("price_item_id"))
            lines.append(f"{row.get('quantity')} {item.unit if item else ''} {item.name if item else 'unknown item'}"
                         + (f" ({item.labor_hours_per_unit:g} hr each)" if item else ""))
        for value in option.get("missing_services", []):
            name, quantity, unit = _missing_entry(value)
            lines.append(f"{quantity:g} {unit} {name} (not priced yet)")
        rows.append({"tier": option.get("tier"), "title": option.get("title"), "description": option.get("description"),
                     "bullets": option.get("bullets", []), "lines": lines, "estimated_total": draft_estimate(option, items, services)})
    return rows


def draft_estimate(option, items=None, services=None):
    """What an option of Caden's comes to from what is priced (materials plus labor at the company rate; unpriced lines left out)."""
    rate = get_labor_rate()
    total = 0.0
    for row in option.get("services", []):
        service = (services or {}).get(row.get("service_id")) if services is not None else db.session.get(Service, row.get("service_id") or 0)
        if service:
            total += float(row.get("multiplier") or 0) * service.example_total
    for row in option.get("items", []):
        item = (items or {}).get(row.get("price_item_id")) if items is not None else db.session.get(PriceItem, row.get("price_item_id") or 0)
        if item:
            total += float(row.get("quantity") or 0) * (item.price + item.labor_hours_per_unit * rate)
    return round(total, 2)


def tier_order_findings(options):
    """A 'fix' finding for every tier that does not cost more than the one below it (from what is priced)."""
    found, below = [], None
    for option in options:
        total = draft_estimate(option)
        if below is not None and total and below[1] and total <= below[1]:
            found.append({"tier": option.get("tier"), "severity": "fix",
                          "problem": f"{option.get('tier')} comes to about ${total:,.2f}, not more than {below[0]} (${below[1]:,.2f}).",
                          "fix": f"Every tier must cost more than the one below: make {below[0]} more economical or give {option.get('tier')} a real upgrade."})
        below = (option.get("tier"), total)
    return found


def caleb_peer_review(client, context_text, scope, options):
    """Caleb reads Caden's draft before anyone sees it, the way a senior electrician checks an estimator's quote.
    {approved, summary, findings: [{tier, severity fix|note, problem, fix}]}, or None when the review cannot be done."""
    caleb = caleb_agent()
    instructions = f"""{CALEB_IDENTITY}
{build_agent_context(caleb) if caleb else ''}

You are peer-reviewing a quote Caden (the quoting agent) drafted, BEFORE the office sees it. Read it like the owner would and find
what is wrong or missing. Be specific: name the tier, the problem and the exact fix (the part, its spec and quantity, or the
better wording). severity "fix" for anything that makes the quote wrong, incomplete, unsafe, not to code or embarrassing to a
client; "note" for a judgment call or something the office should confirm. approved is true only when nothing needs fixing.
summary: one or two plain sentences for the office. Never invent prices.

{REVIEW_QUESTIONS}

{ELECTRICAL_KNOWLEDGE}

{context_text}

CADEN'S SCOPE: {json.dumps(scope) if scope else 'none'}"""
    try:
        response = ask_quote_model(client, instructions=instructions, input=json.dumps(describe_draft(options)),
                                   text={"format": {"type": "json_schema", "name": "powerhouse_peer_review", "schema": REVIEW_SCHEMA, "strict": True}})
    except Exception:  # noqa: BLE001
        app.logger.exception("Caleb's peer review failed")
        return None
    review = _json_or_none(response)
    if not review or not isinstance(review.get("findings"), list) or "approved" not in review:
        return None
    review["findings"] = [f for f in review["findings"] if isinstance(f, dict) and str(f.get("problem") or "").strip()][:30]
    return review


OBSERVATIONS_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["found", "plan"], "properties": {
    "found": {"type": "array", "items": {"type": "string"}}, "plan": {"type": "array", "items": {"type": "string"}}}}


def observation_facts(quote):
    """What the Observations are written from: the request, the site visit, Caden's notes about the site, the options."""
    job = quote.job
    inspection = OnsiteInspection.query.filter_by(job_id=job.id).order_by(OnsiteInspection.updated_at.desc()).first()
    checked = [f"{area}: {item}" for area, items in (inspection.findings.items() if inspection else []) if isinstance(items, list) for item in items]
    scope = quote.scope or {}
    return {"request": job.description or job.title, "home_age": inspection.home_age if inspection else "",
            "technician_observations": inspection.observations if inspection else "", "client_priorities": inspection.client_priorities if inspection else "",
            "checked_on_site": checked[:40], "site": scope.get("site", ""), "assumptions": scope.get("assumptions", [])[:8],
            "options": [{"tier": o.tier, "title": o.title, "description": o.description, "bullets": o.bullets[:8]} for o in sorted(quote.options, key=lambda o: o.position)]}


def observations_by_rules(quote):
    """Observations without the AI: what was seen on site (or asked for), and what the options do."""
    facts = observation_facts(quote)
    found = [line.strip(" -•") for line in (facts["technician_observations"] or "").splitlines() if line.strip(" -•")][:6]
    found += [item.split(": ", 1)[-1] for item in facts["checked_on_site"]][: max(0, 8 - len(found))]
    if not found and facts["request"]:
        found = [f"You asked us about: {facts['request'][:200]}"]
    options = facts["options"]
    plan = [o["description"] or o["title"] for o in options[:1]]
    if len(options) > 1:
        plan.append(f"We've laid out {len(options)} options below, from {options[0]['title']} to {options[-1]['title']}, so you can choose what fits best")
    return {"found": [plain_terms(x) for x in found], "plan": [plain_terms(x) for x in plan if x]}


def write_observations(quote):
    """The proposal's Observations, {found, plan}: written by the AI from the facts (never inventing a condition nobody saw),
    else by the rules. Never raises."""
    facts = observation_facts(quote)
    if OpenAI is not None and os.environ.get("OPENAI_API_KEY"):
        instructions = """You write the "Observations" at the top of an electrical proposal for a homeowner: what we found and what we
are going to do. found: 2 to 6 short bullet sentences about what was seen or asked for at this home (only what the facts say was
checked, observed or asked; never invent a defect, code violation or condition). plan: 2 to 5 short bullet sentences about what we
recommend and will do, in plain words, matching the options. Friendly and professional, no jargon or acronyms, no prices, no
taxes, no part numbers, no sales pressure. Each bullet one sentence, no period at the end."""
        try:
            response = ask_quote_model(OpenAI(max_retries=0), instructions=instructions, input=json.dumps(facts), timeout=45,
                                       text={"format": {"type": "json_schema", "name": "powerhouse_observations", "schema": OBSERVATIONS_SCHEMA, "strict": True}})
            found = _json_or_none(response) or {}
            if isinstance(found.get("found"), list) and isinstance(found.get("plan"), list) and (found["found"] or found["plan"]):
                return {k: [plain_terms(str(x)).strip(" .") for x in found[k] if str(x).strip()][:8] for k in ("found", "plan")}
        except Exception:  # noqa: BLE001
            app.logger.exception("Writing the observations failed; using the rules")
    return observations_by_rules(quote)


@app.route("/quotes/<int:quote_id>/observations/draft", methods=["POST"])
@login_required
def draft_quote_observations(quote_id):
    """Manual edit -> Write them for me: fresh Observations for the page's boxes (nothing is saved until Save)."""
    check_csrf()
    return jsonify(write_observations(db.get_or_404(Quote, quote_id)))


# ---------------- A commercial proposal and its exclusions (1.66.0) ----------------
# The user (Dec 10, 2026): "In generate commercial quote there needs to be an ability for writing a proposal with the ai based on the
# job, a section for exclusions". Write it with Caden fills the page's boxes (ONE AI call, only when pressed, nothing saved); Save
# proposal keeps them (no AI). The presentation and the client's page show the proposal and its Exclusions.
EXCLUSIONS_MAX = 25
PROPOSAL_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["proposal", "scope", "exclusions"],
                   "properties": {"proposal": {"type": "string"}, "scope": {"type": "string"}, "exclusions": {"type": "array", "items": {"type": "string"}}}}


def scope_blocks(text):
    """1.67.0: a Scope of work as drawn: a line starting "-", "•" or "*" is a point (runs of them one list), any other line a paragraph.
    [("p", text) | ("ul", [points])]."""
    blocks = []
    for raw in (text or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if line[:1] in "-•*" and line[1:].strip():
            if not blocks or blocks[-1][0] != "ul":
                blocks.append(("ul", []))
            blocks[-1][1].append(line[1:].strip())
        else:
            blocks.append(("p", line))
    return blocks


app.jinja_env.filters["scope_blocks"] = scope_blocks
STANDARD_EXCLUSIONS = ["Patching, painting and finish repairs to walls, ceilings or floors", "Permit and utility company fees unless listed above",
                       "Work outside normal working hours (Mon–Fri, 7:30am–5:00pm) unless listed above",
                       "Fire alarm, low-voltage, data and security wiring", "Engineering, stamped drawings and load studies",
                       "Asbestos, lead or other hazardous material testing or removal", "Concrete cutting, coring, trenching or excavation unless listed above",
                       "Equipment, fixtures or devices supplied by others, and their warranty"]


def proposal_facts(quote):
    """What a commercial proposal is written from: the job, the site visit, the bid documents' read, the scope (never a price)."""
    job = quote.job
    facts = observation_facts(quote)
    review = quote.bid_review or {}
    facts.update({
        "client": job.client.full_name if job.client else "", "company": (job.client.company_name if job.client else "") or "",
        "job_title": job.title, "site_address": job.job_address, "labor_rate": dict(COMMERCIAL_RATE_KEYS).get(quote.rate_key or "standard", ""),
        "bid_summary": review.get("summary", ""), "watch_out": [{"kind": w.get("kind"), "title": w.get("title"), "detail": w.get("detail")}
                                                                 for w in review.get("watch_out", []) if isinstance(w, dict)][:20],
        "lines": [f"{'%g' % line.multiplier} × {line.service_name}" for o in quote.options for line in o.lines][:60],
        "current_proposal": quote.introduction or "", "current_scope": quote.scope_of_work or "", "current_exclusions": quote.exclusions})
    return facts


def proposal_by_rules(quote):
    """A proposal without the AI: the job's scope in plain words, and the standard exclusions plus what the bid documents said to exclude."""
    job = quote.job
    option = (sorted(quote.options, key=lambda o: o.position) or [None])[-1]
    who = (job.client.company_name or job.client.full_name) if job.client else "you"
    scope = (option.description or option.title) if option else (job.description or job.title)
    words = [f"Power House Electrical Solutions is pleased to submit this proposal to {who} for {job.title}"
             + (f" at {job.job_address}" if job.job_address else "") + ".",
             "All work is performed by licensed electricians to the current National Electrical Code and local requirements, during "
             "normal working hours unless noted, and the work area is left clean at the end of each day."]
    review = quote.bid_review or {}
    excluded = [w.get("title") for w in review.get("watch_out", []) if isinstance(w, dict) and w.get("kind") == "exclude" and w.get("title")]
    points = [b for b in (option.bullets if option else []) if "craftsmanship warrant" not in b.lower()] or \
        [f"{'%g' % line.multiplier} × {line.service_name}" for line in (option.lines if option else [])]
    scope_text = "\n".join(([scope.strip()] if scope and scope.strip() else []) + [f"- {p}" for p in points[:30]])
    return {"proposal": "\n\n".join(w for w in words if w), "scope": scope_text, "exclusions": excluded + [e for e in STANDARD_EXCLUSIONS if e not in excluded]}


def write_proposal(quote):
    """{proposal, exclusions, how}: written by the AI from the job (never a price, never a promise the facts don't hold), else by the
    rules. Never raises."""
    if OpenAI is not None and os.environ.get("OPENAI_API_KEY"):
        instructions = """You write a commercial electrical contractor's proposal for Power House Electrical Solutions, from the facts given.
proposal: the proposal letter in plain professional words, 3 to 5 short paragraphs separated by a blank line: who it is for and the project,
our understanding of the work, how we will do it (licensed electricians, code, working hours, clean-up, coordination with the owner), and a short close. Never a price,
rate, tax, part number or payment term; never promise a schedule, permit, warranty or anything the facts do not say. It is a
commercial proposal: no fluff, no marketing, no homeowner language, no adjectives like premium or peace of mind; trade terms are fine.
scope: the Scope of work: one or two plain sentences describing the work, then one line per item of work, each starting "- " (what,
how many, where, from the lines and the bid documents; trade terms and sizes are fine; never a quantity we were not given, never a price).
exclusions: 5 to 15 short lines, each something this proposal does NOT include that the owner could reasonably assume it does: anything
the bid documents said to exclude or left unclear, work by other trades, patching and painting, permits or fees not listed, work outside
normal hours, hazardous materials, engineering. Each line a few words, no period at the end. Keep a current exclusion that still fits."""
        try:
            response = ask_quote_model(OpenAI(max_retries=0), instructions=instructions, input=json.dumps(proposal_facts(quote), default=str), timeout=60,
                                       text={"format": {"type": "json_schema", "name": "powerhouse_proposal", "schema": PROPOSAL_SCHEMA, "strict": True}})
            found = _json_or_none(response) or {}
            text = str(found.get("proposal") or "").strip()
            rows = [plain_terms(str(x)).strip(" .;") for x in found.get("exclusions") or [] if str(x).strip()]
            if text:
                return {"proposal": text, "scope": str(found.get("scope") or "").strip(), "exclusions": rows[:EXCLUSIONS_MAX], "how": "ai"}
        except Exception:  # noqa: BLE001
            app.logger.exception("Writing the proposal failed; using the rules")
    return dict(proposal_by_rules(quote), how="rules")


def save_exclusions(quote, text):
    rows = [line.strip(" -•\t").strip() for line in (text or "").splitlines()]
    quote.exclusions_json = json.dumps([r[:300] for r in rows if r][:EXCLUSIONS_MAX])


@app.route("/quotes/<int:quote_id>/proposal/write", methods=["POST"])
@login_required
def write_quote_proposal(quote_id):
    """Write it with Caden: a proposal and exclusions for the page's boxes (nothing is saved until Save proposal)."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    db.session.commit()                         # never hold the database while the AI writes
    return jsonify(write_proposal(quote))


@app.route("/quotes/<int:quote_id>/proposal", methods=["POST"])
@login_required
def save_quote_proposal(quote_id):
    """Save the proposal and its exclusions as typed (no AI)."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    quote.introduction = request.form.get("proposal", "").strip()
    if "scope_of_work" in request.form:
        quote.scope_of_work = request.form.get("scope_of_work", "").strip()
    save_exclusions(quote, request.form.get("exclusions", ""))
    quote.proposal_saved_at = datetime.utcnow()
    db.session.commit()
    flash("Saved the proposal, its scope of work and its exclusions.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#proposal")


# ---------------- Commercial quotes (1.58.0): the rate sheet, bid documents, where each price came from ----------------
COMMERCIAL_RATE_KEYS = [("standard", "Standard (Mon–Fri, 7:30am–5:00pm)"), ("saturday", "Saturday (time-and-a-half)"),
                        ("emergency", "Emergency (time-and-a-half)"), ("sunday", "Sunday or observed holiday (double time)")]
COMMERCIAL_RATES_DEFAULT = {"standard": 125.0, "saturday": 187.5, "emergency": 187.5, "sunday": 250.0}
COMMERCIAL_TRAVEL_DEFAULT = [[25, 0.0], [45, 50.0], [65, 100.0], [85, 175.0]]     # up to N miles from Power House: a flat fee per dispatch
COMMERCIAL_MINIMUMS = ["Standard service call: 2-hour minimum", "Saturday: 3-hour minimum", "Sunday / holiday: 4-hour minimum",
                       "Emergency dispatch: 4-hour minimum at the emergency rate", "Billed in 15-minute increments after the minimum"]


def commercial_rates():
    """The Commercial & Industrial rate sheet (Settings -> Commercial rate sheet): {rates: {key: $/hr per tech}, travel: [[miles, fee]]}."""
    if has_request_context() and "commercial_rates" in g:
        return g.commercial_rates
    setting = db.session.get(CompanySetting, "commercial_rates")
    try:
        saved = json.loads(setting.value) if setting and setting.value else {}
    except ValueError:
        saved = {}
    rates = dict(COMMERCIAL_RATES_DEFAULT)
    for key in rates:
        try:
            if float((saved.get("rates") or {}).get(key)) >= 0:
                rates[key] = float(saved["rates"][key])
        except (TypeError, ValueError):
            pass
    travel = saved.get("travel") if isinstance(saved.get("travel"), list) and len(saved.get("travel")) == len(COMMERCIAL_TRAVEL_DEFAULT) else COMMERCIAL_TRAVEL_DEFAULT
    value = {"rates": rates, "travel": [[float(m), float(f)] for m, f in travel]}
    if has_request_context():
        g.commercial_rates = value
    return value


def commercial_rate(key):
    rates = commercial_rates()["rates"]
    return rates.get(key or "standard", rates["standard"])


def commercial_travel_fee(miles):
    """The flat travel fee for a dispatch this far from Power House; None past the last band (a custom quote) or with no distance."""
    if miles is None:
        return None
    for limit, fee in commercial_rates()["travel"]:
        if miles <= limit:
            return fee
    return None


def _note_line_source(line, item):
    """Remember where a line's price came from: Cooper's page and part number (or the Pricing Sheet), the price then, and when."""
    line.source_item_id = item.id
    line.source_url = (item.product_url or "")[:400]
    line.source_note = (f"Cooper {item.cooper_part_number}" if item.cooper_part_number else "" if item.product_url else "Pricing Sheet")[:255]
    line.source_price = item.price
    line.source_at = datetime.utcnow()


def _line_rate(line, quote):
    rate = quote.labor_rate
    if abs((line.labor_rate_snapshot or 0) - rate) > 1e-9:
        line.labor_rate_snapshot = rate
        if line.material_unit_price is not None:
            line.unit_price = line.material_unit_price + (line.labor_hours_per_unit or 0) * rate


def _quote_lines_before_flush(session, flush_context, instances):
    """Every quote line, however it was made: priced from a Pricing Sheet item -> its source is kept; on a commercial draft ->
    its labor is at the rate sheet's rate (one place, so no way of adding a line can miss it)."""
    for obj in list(session.new) + list(session.dirty):
        if not isinstance(obj, QuoteOptionService):
            continue
        item = obj.price_item
        if item is not None and item.id is not None and obj.source_item_id != item.id:
            _note_line_source(obj, item)
        quote = obj.option.quote if obj.option is not None else None
        if quote is not None and quote.kind == "commercial" and quote.status == "draft":
            _line_rate(obj, quote)


sa_event.listen(db.session, "before_flush", _quote_lines_before_flush)


def set_line_source(line, typed, price):
    """Where a typed price came from (a link or a few words), kept with the price and the day. Unchanged words change nothing."""
    typed = " ".join(str(typed or "").split())
    if typed == (line.source_url or line.source_note or ""):
        return
    is_link = bool(re.match(r"https?://", typed, re.IGNORECASE))
    line.source_url = typed[:400] if is_link else ""
    line.source_note = "" if is_link else typed[:255]
    line.source_price = price if typed else None
    line.source_at = datetime.utcnow() if typed else None
    line.source_item_id = line.price_item_id if typed else None


def reprice_quote_labor(quote):
    """The quote's kind or rate changed: every line's labor goes to the new rate, and travel is worked out again."""
    rate = quote.labor_rate
    for option in quote.options:
        for line in option.lines:
            line.labor_rate_snapshot = rate
            if line.material_unit_price is not None:
                line.unit_price = line.material_unit_price + (line.labor_hours_per_unit or 0) * rate
    try:
        refresh_quote_travel(quote)
    except Exception:  # noqa: BLE001 — travel needs an address; the quote page says so
        pass


@app.route("/quotes/<int:quote_id>/rate", methods=["POST"])
@login_required
def set_quote_rate(quote_id):
    """A commercial quote's labor rate from the rate sheet: Standard, Saturday, Emergency or Sunday/holiday."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    key = request.form.get("rate_key", "")
    if quote.status == "draft" and key in dict(COMMERCIAL_RATE_KEYS) and quote.rate_key != key:
        quote.rate_key = key
        reprice_quote_labor(quote)
        db.session.commit()
        flash(f"Labor is now at the {dict(COMMERCIAL_RATE_KEYS)[key].split(' (')[0]} rate: ${commercial_rate(key):,.2f} per hour per tech.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#commercial")


@app.route("/settings/commercial-rates", methods=["POST"])
@login_required
def save_commercial_rates():
    check_csrf()
    try:
        rates = {key: float(request.form.get(f"rate_{key}", "")) for key, _ in COMMERCIAL_RATE_KEYS}
        travel = [[float(request.form.get(f"miles_{i}", "")), float(request.form.get(f"fee_{i}", ""))] for i in range(len(COMMERCIAL_TRAVEL_DEFAULT))]
        if any(v < 0 or v > 2000 for v in rates.values()) or any(m <= 0 or f < 0 for m, f in travel) or [m for m, _ in travel] != sorted(m for m, _ in travel):
            raise ValueError
    except ValueError:
        flash("Rates and fees must be numbers of 0 or more, and the mile bands must go up.", "error")
        return redirect(url_for("settings") + "#commercial-rates")
    set_company_setting("commercial_rates", json.dumps({"rates": rates, "travel": travel}))
    g.pop("commercial_rates", None)
    flash("Saved the commercial rate sheet. Draft commercial quotes use it from now on.", "success")
    return redirect(url_for("settings") + "#commercial-rates")


# ---- Power House's golden rules: always true, whatever Caden thinks ----
GOLDEN_RULES = ["When the job is a service upgrade, the top option (the highest tier) always includes a whole-home automatic transfer switch."]
SERVICE_UPGRADE_WORDS = re.compile(
    r"\bservice\s+(?:upgrade|change|replacement|swap|increase)|\bupgrad\w*\s+(?:the\s+|their\s+|my\s+|your\s+|electric(?:al)?\s+)*service\b|"
    r"\b(?:100|150|200|225|300|320|400)\s*-?\s*(?:a|amps?)\b\s+(?:electric(?:al)?\s+)?service\b|\bheavy[- ]up\b|\bnew\s+(?:electric(?:al)?\s+)?service\b",
    re.IGNORECASE)
TRANSFER_SWITCH_WORDS = re.compile(r"transfer\s+switch|\bATS\b", re.IGNORECASE)


def is_service_upgrade(job, quote):
    said = [getattr(m, "content", "") or "" for m in getattr(quote, "messages", None) or [] if getattr(m, "role", "") == "user"]
    words = " ".join([getattr(job, "title", "") or "", getattr(job, "description", "") or ""] + said)
    return bool(SERVICE_UPGRADE_WORDS.search(words))


def apply_golden_rules(job, quote, result):
    """A residential service upgrade: the top option always carries a whole-home transfer switch (added as a part to price when
    Caden left it out). Returns the notes of what it added."""
    options = [o for o in result.get("options") or [] if isinstance(o, dict)]
    if getattr(quote, "kind", "") == "commercial" or not options or not is_service_upgrade(job, quote):
        return []
    top = options[-1]
    names = {s.id: s.name for s in Service.query.filter(Service.id.in_([x.get("service_id") for x in top.get("services") or [] if isinstance(x, dict)])).all()} \
        if top.get("services") else {}
    said = " ".join([top.get("title") or "", top.get("description") or ""] + [str(b) for b in top.get("bullets") or []] +
                    [str(p.get("name")) for p in top.get("missing_services") or []] + list(names.values()))
    if TRANSFER_SWITCH_WORDS.search(said):
        return []
    top.setdefault("missing_services", []).append({"name": "Whole-home automatic transfer switch", "quantity": 1, "unit": "ea"})
    top["bullets"] = list(top.get("bullets") or []) + ["Whole-home automatic transfer switch"]
    return [f"Golden rule: a service upgrade's top option includes a whole-home transfer switch, so it was added to {top.get('tier', 'the top option')}."]


# ---- Bid documents: upload them, Caden says what to look out for and the line items, Cooper prices what it can ----
BID_EXTENSIONS = {".pdf", ".docx", ".txt", ".md", ".csv"}
BID_TEXT_CAP = 150000


def bid_doc_dir():
    path = os.path.join(app.instance_path, "bid-docs")
    os.makedirs(path, exist_ok=True)
    return path


def read_bid_file(path, extension):
    if extension == ".docx":
        with zipfile.ZipFile(path) as archive:
            xml = archive.read("word/document.xml").decode("utf-8", "replace")
        xml = re.sub(r"</w:p>", "\n", xml)
        return re.sub(r"\n{3,}", "\n\n", Markup(re.sub(r"<[^>]+>", "", xml)).unescape()).strip()[:80000]
    return extract_reference_text(path, extension)


def bid_documents_text(quote, cap=BID_TEXT_CAP):
    parts, left = [], cap
    for doc in quote.bid_documents:
        chunk = (doc.extracted_text or "(no text could be read from this file)")[:max(left, 0)]
        parts.append(f"=== {doc.original_name} ===\n{chunk}")
        left -= len(chunk)
    return "\n\n".join(parts)


BID_REVIEW_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["summary", "watch_out", "lines", "title", "description", "bullets"], "properties": {
    "summary": {"type": "string"},
    "watch_out": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["kind", "title", "detail", "where"], "properties": {
        "kind": {"type": "string", "enum": ["missing", "risk", "clarify", "exclude", "terms"]}, "title": {"type": "string"},
        "detail": {"type": "string"}, "where": {"type": "string"}}}},
    "lines": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "quantity", "unit", "note"], "properties": {
        "name": {"type": "string"}, "quantity": {"type": "number"}, "unit": {"type": "string", "enum": ["ea", "ft", "roll", "box", "lb", "job"]},
        "note": {"type": "string"}}}},
    "title": {"type": "string"}, "description": {"type": "string"}, "bullets": {"type": "array", "items": {"type": "string"}}}}
BID_WATCH_KINDS = {"missing": "Missing from the scope", "risk": "Risk", "clarify": "Ask or clarify", "exclude": "Exclude it", "terms": "Terms they ask for"}


def review_bid_documents(quote):
    """ONE AI call: Caden reads the bid documents (an RFQ, a scope of work, specs, our draft) and says what to look out for and
    the line items to price. Never a price. Returns the review (saved on the quote by the caller)."""
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("The AI connection is not active: add the OpenAI API key on PythonAnywhere and reload.")
    job = quote.job
    have = [f"{'%g' % line.multiplier} x {line.service_name}" for option in quote.options for line in option.lines]
    instructions = f"""You are Caden, the estimator's assistant at Power House Electrical Solutions, an electrical contractor in
central Pennsylvania. The office is bidding a COMMERCIAL job and gives you its bid documents (an owner's RFQ or scope of work,
specifications or drawings' notes, and sometimes our own draft proposal or work order). Read every document carefully.

1. watch_out: what the estimator must look out for before pricing and sending, most important first. Be specific and practical:
   - missing: work the documents require that is easy to miss, or that our draft/work order leaves out or does not price.
   - risk: design problems, conflicts between documents, code questions (NFPA 70/110 etc.), live loads and shutdowns, access,
     coordination with other trades, equipment that may not work together.
   - clarify: facts to confirm with the owner before pricing (quantities, who supplies what, existing conditions).
   - exclude: things we should state as excluded or by others so they are not assumed included (permits, arc-flash studies,
     load-bank testing, patching and painting, controls by others...).
   - terms: what the RFQ asks a bidder to state or provide (rates, markups, validity, schedule, insurance, bonds, prevailing
     wage, submittals, a scope matrix). Also flag arithmetic that does not add up in any draft.
   where: the document and section/page it comes from ("RFQ §10"), or "" when general.
2. lines: the line items to price for OUR (electrical) scope: each material or piece of equipment by a plain name with its size
   and type ("150A 3-pole breaker, Square D", "1-1/4 in EMT", "4/0 copper THHN"), the quantity the documents give (estimate it
   when they don't and say so in note) and the unit; labor-only tasks as unit "job". Never a price. Do not repeat what the quote
   already has: {json.dumps(have[:80])}.
3. title, description and bullets: the option's scope for the client. {COMMERCIAL_RULES}
summary: two or three sentences on what the job is and the bid package we are pricing."""
    text_in = f"JOB: {json.dumps({'title': job.title, 'request': job.description, 'address': job.job_address})}\n\nBID DOCUMENTS:\n{bid_documents_text(quote)}"
    response = ask_quote_model(OpenAI(max_retries=0), instructions=cap_instructions(instructions), input=text_in, timeout=180,
                               text={"format": {"type": "json_schema", "name": "powerhouse_bid_review", "schema": BID_REVIEW_SCHEMA, "strict": True}})
    found = json.loads(response.output_text)
    found["watch_out"] = [w for w in found.get("watch_out") or [] if isinstance(w, dict) and str(w.get("title") or "").strip()][:40]
    found["lines"] = [l for l in found.get("lines") or [] if isinstance(l, dict) and str(l.get("name") or "").strip()][:120]
    found["read_at"] = datetime.utcnow().strftime("%b %-d, %Y %-I:%M %p UTC")
    found["documents"] = [d.original_name for d in quote.bid_documents]
    return found


def cooper_price_lines(quote):
    """Price every unpriced line of a commercial quote that clearly matches one Pricing Sheet item (Cooper's prices: the item's
    product page and part number are kept on the line). The rest stay under Needs a price. Returns (priced, left)."""
    priced = left = 0
    for option in quote.options:
        for line in option.lines:
            if not line.is_missing:
                continue
            strong = [(score, item) for score, item in sheet_matches(line.service_name, limit=3) if score >= SHEET_AUTO_SCORE]
            if strong and len({item.price for _, item in strong}) == 1:
                best = sorted(strong, key=lambda row: (not (row[1].cooper_part_number or row[1].product_url), -row[0]))[0][1]
                price_line_from_item(line, best)
                _note_line_source(line, best)
                priced += 1
            else:
                left += 1
    return priced, left


def commercial_option(quote):
    """The commercial quote's option (made when there is none yet)."""
    if quote.options:
        return quote.options[-1]
    tier = quote_tiers(quote.option_count or 1)[-1]
    option = QuoteOption(tier=tier, title=quote.job.title or "Scope of work", description="", bullets_json="[]", position=0)
    quote.options.append(option)
    return option


def _back_to_commercial(quote):
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#commercial")


@app.route("/quotes/<int:quote_id>/documents", methods=["POST"])
@login_required
def upload_bid_documents(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    files = [f for f in request.files.getlist("documents") if f and f.filename]
    if not files:
        flash("Choose the bid documents to upload (PDF, Word .docx or text).", "error")
        return _back_to_commercial(quote)
    added, unread = [], []
    for upload in files[:10]:
        extension = os.path.splitext(upload.filename)[1].lower()
        if extension not in BID_EXTENSIONS:
            flash(f"{upload.filename}: bid documents must be PDF, Word (.docx) or text files.", "error")
            continue
        stored = f"{quote.id}-{secrets.token_hex(8)}-{secure_filename(upload.filename)}"[:255]
        path = os.path.join(bid_doc_dir(), stored)
        upload.save(path)
        try:
            extracted = read_bid_file(path, extension)
        except Exception:  # noqa: BLE001
            app.logger.exception("Reading a bid document failed")
            extracted = ""
        if not extracted:
            unread.append(upload.filename)
        quote.documents.append(QuoteDocument(original_name=upload.filename[:255], stored_name=stored, extracted_text=extracted,
                                             uploaded_by_user_id=current_user.id))
        added.append(upload.filename)
    db.session.commit()
    if added:
        flash(f"Uploaded {', '.join(added)}." + (f" No text could be read from {', '.join(unread)} (a scanned picture?): type its key points in the chat." if unread else
              " Press Read them with Caden."), "success" if not unread else "error")
    return _back_to_commercial(quote)


@app.route("/quotes/<int:quote_id>/documents/<int:doc_id>")
@login_required
def bid_document_file(quote_id, doc_id):
    doc = db.get_or_404(QuoteDocument, doc_id)
    if doc.quote_id != quote_id:
        abort(404)
    return send_from_directory(bid_doc_dir(), doc.stored_name, as_attachment=False, download_name=doc.original_name)


@app.route("/quotes/<int:quote_id>/documents/<int:doc_id>/remove", methods=["POST"])
@login_required
def remove_bid_document(quote_id, doc_id):
    """Take a document off this quote (the file and its row are kept; it is only no longer read)."""
    check_csrf()
    doc = db.get_or_404(QuoteDocument, doc_id)
    if doc.quote_id == quote_id and doc.removed_at is None:
        doc.removed_at = datetime.utcnow()
        db.session.commit()
        flash(f"Took {doc.original_name} off this quote.", "success")
    return _back_to_commercial(doc.quote)


@app.route("/quotes/<int:quote_id>/bid-review", methods=["POST"])
@login_required
def read_bid_documents(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote_needs_setup(quote):
        flash(SETUP_FIRST, "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id))
    if not quote.bid_documents:
        flash("Upload the bid documents first.", "error")
        return _back_to_commercial(quote)
    db.session.commit()
    try:
        found = review_bid_documents(quote)
    except Exception as exc:  # noqa: BLE001
        app.logger.exception("Reading the bid documents failed")
        flash(f"Caden could not read the documents: {describe_ai_error(exc)}", "error")
        return _back_to_commercial(quote)
    quote.bid_review_json = json.dumps(found)
    db.session.commit()
    flash(f"Caden read {len(found['documents'])} document{'' if len(found['documents']) == 1 else 's'}: {len(found['watch_out'])} things to look out for and "
          f"{len(found['lines'])} line items.", "success")
    return _back_to_commercial(quote)


@app.route("/quotes/<int:quote_id>/bid-review/use", methods=["POST"])
@login_required
def use_bid_review(quote_id):
    """Put the ticked line items on the quote (and, when ticked, the scope wording), then price what Cooper can."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    review = quote.bid_review
    if quote.status != "draft" or not review:
        return _back_to_commercial(quote)
    if caden_busy(quote):
        flash("Caden is still building the options. Wait for him to finish first.", "error")
        return _back_to_commercial(quote)
    option = commercial_option(quote)
    picked = {int(i) for i in request.form.getlist("line") if i.isdigit()}
    added = 0
    for index, row in enumerate(review.get("lines") or []):
        if index not in picked:
            continue
        name, quantity, unit = _missing_entry(row)
        if not name or any(normalize_item_name(name) == normalize_item_name(l.service_name) for l in option.lines):
            continue
        option.lines.append(QuoteOptionService(service_name=name[:180], example_quantity="Pricing pending", multiplier=quantity, unit_price=0,
                                               manually_edited=True, position=len(option.lines)))
        added += 1
    if request.form.get("use_scope"):
        option.title = (review.get("title") or option.title)[:180]
        option.description = review.get("description") or option.description
        option.bullets_json = json.dumps([str(b).strip() for b in review.get("bullets") or [] if str(b).strip()])
        option.manually_edited = True
    db.session.flush()
    priced, left = cooper_price_lines(quote)
    quote.messages.append(QuoteMessage(role="user", content=f"Added {added} line items from the bid documents to the option. Keep them when reworking."))
    db.session.commit()
    flash(f"Added {added} line item{'' if added == 1 else 's'}. Priced {priced} from Cooper / the Pricing Sheet; {left} still need a price.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + ("#needs-price" if left else "#commercial"))


@app.route("/quotes/<int:quote_id>/cooper-prices", methods=["POST"])
@login_required
def find_cooper_prices(quote_id):
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    if quote.status == "draft":
        priced, left = cooper_price_lines(quote)
        db.session.commit()
        flash(f"Priced {priced} line{'' if priced == 1 else 's'} from Cooper / the Pricing Sheet; {left} still need a price (pick them under Needs a price).", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + ("#needs-price" if quote.status == "draft" else ""))


# ---- Generator maintenance plans (the SASD agreement's four levels) as Services ----
MAINTENANCE_SCOPE = ("Preventative maintenance to manufacturer-recommended procedures: oil and filter change; inspection and cleaning of "
                     "the generator; battery test and charging check; wiring and connections; fuel system, fuel filters, fuel quality and "
                     "level; air intake and air cleaner; cooling system, hoses, belts, coolant and radiator; exhaust; control panel, gauges, "
                     "alarms and shutdowns; voltage and frequency readings; transfer switch inspection; start-and-run test; transfer switch "
                     "test (no load); load test with the customer's consent; infrared scans of the generator and main connections; returned "
                     "to automatic; written report with recommendations.")
MAINTENANCE_PLANS = [
    ("Bronze", 971.16, "One scheduled maintenance visit a year; Bronze priority for emergency service (subject to availability)."),
    ("Silver", 1610.09, "Two scheduled visits a year (every 6 months); everything in Bronze plus engine oil and diesel fuel sampling with "
                        "analysis and report; 5% off labor for additional repairs; Silver priority for emergency service (subject to availability)."),
    ("Gold", 2409.89, "Two scheduled visits a year (every 6 months); everything in Silver plus an annual 2-hour load bank test; 5% off labor "
                      "for additional repairs; Gold priority for emergency service (subject to availability)."),
    ("Platinum", 3397.09, "Four scheduled visits a year (quarterly); everything in Gold; discounted replacement parts (oil, filters, spark "
                          "plugs); Platinum priority for emergency service (within 24 hours)."),
]


app.jinja_env.globals.update(commercial_rates=commercial_rates, COMMERCIAL_RATE_KEYS=COMMERCIAL_RATE_KEYS, COMMERCIAL_MINIMUMS=COMMERCIAL_MINIMUMS,
                              commercial_travel_fee=commercial_travel_fee, BID_WATCH_KINDS=BID_WATCH_KINDS)


def maintenance_plans_once():
    """Add the four generator maintenance plans to the Services library once (Setting maintenance_plans_added); a plan
    someone renamed, edited or removed is never added again."""
    if db.session.get(CompanySetting, "maintenance_plans_added"):
        return
    if Service.query.first() is None:
        return              # a brand-new, empty install: added on the first start once it has a Services library
    for level, price, what in MAINTENANCE_PLANS:
        name = f"Generator maintenance plan — {level}"
        if Service.query.filter_by(name=name).first():
            continue
        service = Service(name=name, category="Generator maintenance", example_quantity="1 year", estimated_labor_hours=0, markets="commercial",
                          description=f"{level} plan, per year: {what}\n\nEvery visit: {MAINTENANCE_SCOPE}")
        service.items.append(ServiceItem(name=f"{level} generator maintenance plan (1 year)", quantity=1, unit="year", unit_price=price, position=0))
        db.session.add(service)
    db.session.add(CompanySetting(key="maintenance_plans_added", value=datetime.utcnow().isoformat()))
    db.session.commit()


def maintenance_plans_commercial_once():
    """1.90.0: the four plans are the commercial (SASD) agreement's, so their Services are commercial-only (a residential quote never
    pulls them). Once (Setting maintenance_plans_commercial_once), and only a plan Service still on 'both'."""
    if db.session.get(CompanySetting, "maintenance_plans_commercial_once"):
        return
    names = [f"Generator maintenance plan — {level}" for level, _, _ in MAINTENANCE_PLANS]
    Service.query.filter(Service.name.in_(names), Service.category == "Generator maintenance", Service.markets == "both").update(
        {Service.markets: "commercial"}, synchronize_session=False)
    db.session.add(CompanySetting(key="maintenance_plans_commercial_once", value=datetime.utcnow().isoformat()))
    db.session.commit()


COMMERCIAL_RULES = """THIS IS A COMMERCIAL QUOTE. It overrides any wording or style rule above: no fluff, no marketing, no homeowner
language, no adjectives like premium, beautiful or peace of mind. Title: the scope in a few words. Description: one or two plain
sentences of what is installed and where. Bullets: the scope items only, each a short line (what, how many, where; trade terms and
sizes are fine), no prices. No observations of the home, no upsell."""


QUOTE_PLAN_SCHEMA_PARTS = {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["name", "quantity", "unit"],
                           "properties": {"name": {"type": "string"}, "quantity": {"type": "number"},
                                          "unit": {"type": "string", "enum": ["ea", "ft", "roll", "box", "lb", "job"]}}}}


def build_ai_quote_response(job, quote):
    """Caden's options, in ONE call (about 30 seconds): he is given the job, the site visit, any lighting layout or generator
    work, and the Services library (never the Pricing Sheet). Each option uses premade Services where one fits; anything else
    is listed as parts by name, quantity and unit, and the office picks each part's Pricing Sheet item itself (Needs a price).
    Caden never chooses a Pricing Sheet item. Returns the plan in the shape apply_ai_quote_options takes."""
    if db.session.new or db.session.dirty or db.session.deleted:
        db.session.commit()             # nothing may stay half-written while the AI thinks: SQLite lets one connection write at a time
    if OpenAI is None:
        raise RuntimeError("The OpenAI Python package is not installed.")
    QUOTE_STEPS.clear()
    BUILD_STARTED[0] = time.monotonic()
    caden_stage("Reading the request and your services")
    services = [dict({"service_id": s.id, "name": s.name, "description": (s.description or "")[:240], "covers": s.example_quantity,
                      "parts": [i.current_name for i in s.items][:12]},
                     **({"option_group": s.option_group_id, "option": option_label(s), "option_sort": s.option_sort} if s.option_group_id else {}))
                for s in services_for(quote).order_by(Service.name).all()]
    tiers = quote_tiers(getattr(quote, "option_count", 6))
    agent = AiAgent.query.filter(db.func.lower(AiAgent.name) == "caden", AiAgent.active.is_(True)).first()
    inspection = OnsiteInspection.query.filter_by(job_id=job.id).order_by(OnsiteInspection.updated_at.desc()).first() if getattr(job, "id", None) else None
    site = {"home_age": inspection.home_age, "checked": inspection.findings, "observed": inspection.observations,
            "client_priorities": inspection.client_priorities, "top_sellers": inspection.top_sellers} if inspection else "No site visit saved."
    lighting_note = ("LIGHTING: the app lays out this room's lights itself (the fixture, how many, and the wire and connectors). Do not list the "
                     "light fixtures, wire or cable connectors; list the switches or dimmers and anything else the lights need. Never ask about the "
                     "number of lights or which light to use.\n") if getattr(quote, "lighting_room", None) else ""
    golden = "" if getattr(quote, "kind", "") == "commercial" else "POWER HOUSE GOLDEN RULES (always, whatever else you decide):\n" + "\n".join("- " + r for r in GOLDEN_RULES) + "\n"
    bid = ""
    if getattr(quote, "kind", "") == "commercial" and getattr(quote, "bid_documents", None):
        watch = [f"{w.get('kind')}: {w.get('title')}" for w in (quote.bid_review or {}).get("watch_out") or []][:30]
        bid = (f"BID DOCUMENTS (the owner's RFQ / scope of work; build the scope from them):\n{bid_documents_text(quote, cap=40000)}\n"
               + (f"WHAT TO LOOK OUT FOR (already found): {json.dumps(watch)}\n" if watch else ""))
    said = " ".join(msg.content for msg in getattr(quote, "messages", []) if msg.role == "user" and not msg.content.startswith("Manual option edit"))
    memory = memory_prompt(quote_memories_for(job, quote, said))     # 1.80.0: the stored quotes most like this job (no AI call)
    instructions = f"""You are Caden, the quoting assistant for Power House Electrical Solutions.
{build_agent_context(agent)[:12000]}

OPTION_COUNT: {len(tiers)}
REQUIRED_TIERS_IN_ORDER: {json.dumps(tiers)}
Build EXACTLY {len(tiers)} option{'' if len(tiers) == 1 else 's'}, one for each tier, in this order: {json.dumps(tiers)}. Each tier does more (or
better) than the one below it. Always use a premade Service from SERVICE_LIBRARY when one covers the work (service_id and how many: if a
Service covers 1 light and the job needs 4, multiplier 4). For anything a Service does not cover, list the parts in "parts": a plain
name with its size and type ("100A #2 SER aluminum cable", "3/4 in PVC conduit", "50A 2-pole QO breaker"), the quantity and the unit.
Services with the same "option_group" are the same work at different levels: a higher "option_sort" is more premium (10 basic, 20 better,
30 best). Use ONE option of a group per tier: the lower tiers take the lower options, the upper tiers the higher ones, never a less premium
option in a higher tier than in the tier below it.
Never give a price and never pick a catalog item: the office picks each part's Pricing Sheet item itself. Use the quantities the
office typed. {COMMERCIAL_RULES if getattr(quote, "kind", "") == "commercial" else "Write titles, descriptions and bullets for a homeowner (plain words, no trade jargon, no prices)."}
{lighting_note}
JOB: {json.dumps({'title': job.title, 'request': job.description, 'address': job.job_address})}
SITE VISIT: {json.dumps(site)}
GENERATOR_WORK (saved on this job from Generators -> Sizing / Upgrading):
{generator_context(job) or "Nothing saved for this job."}
When the request involves a generator, build the generator scope from GENERATOR_WORK (the model, the transfer switch, the wire,
ground, conduit and gas pipe sizes it lists, the pad, the rip-out of an old unit) and say you used it; otherwise ignore it.
{golden}{bid}{memory}SERVICE_LIBRARY:
{json.dumps(services)}"""
    option = {"type": "object", "additionalProperties": False, "required": ["tier", "title", "description", "bullets", "services", "parts"], "properties": {
        "tier": {"type": "string", "enum": tiers}, "title": {"type": "string"}, "description": {"type": "string"},
        "bullets": {"type": "array", "items": {"type": "string"}},
        "services": {"type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["service_id", "multiplier"],
                                                "properties": {"service_id": {"type": "integer"}, "multiplier": {"type": "number"}}}},
        "parts": QUOTE_PLAN_SCHEMA_PARTS}}
    schema = {"type": "object", "additionalProperties": False, "required": ["ready", "message", "questions", "quote_title", "introduction", "options"],
              "properties": {"ready": {"type": "boolean"}, "message": {"type": "string"}, "questions": {"type": "array", "items": {"type": "string"}},
                             "quote_title": {"type": "string"}, "introduction": {"type": "string"}, "options": {"type": "array", "items": option}}}
    conversation = [{"role": m.role, "content": m.content} for m in quote.messages[-14:]]
    args = {"instructions": cap_instructions(instructions), "text": {"format": {"type": "json_schema", "name": "powerhouse_quote_plan", "schema": schema, "strict": True}}}
    client = OpenAI(max_retries=0)
    caden_stage("Building your options with the AI")
    result = json.loads(ask_quote_model(client, input=conversation, **args).output_text)
    if not result.get("ready") and not [q for q in result.get("questions", []) if str(q).strip()]:
        caden_stage("Building your options with the AI (second pass)")
        result = json.loads(ask_quote_model(client, input=conversation + [{"role": "user", "content": "Build all the options now with stated assumptions."}], **args).output_text)
    if result.get("ready") and [o.get("tier") for o in result.get("options", []) if isinstance(o, dict)] != tiers:
        caden_stage(f"Making it exactly {len(tiers)} options")
        retry = json.loads(ask_quote_model(client, input=conversation + [{"role": "assistant", "content": json.dumps(result)}, {"role": "user", "content":
            f"Rebuild it as exactly {len(tiers)} options, one per tier in this order: {json.dumps(tiers)}."}], **args).output_text)
        if retry.get("ready"):
            result = retry
    caden_stage("Saving the options")
    for opt in result.get("options", []) if isinstance(result.get("options"), list) else []:
        if isinstance(opt, dict):           # the plan as apply_ai_quote_options takes it; Caden never picks a Pricing Sheet item
            parts = opt.get("parts") if isinstance(opt.get("parts"), list) else opt.get("missing_services", [])
            opt["missing_services"] = [p for p in parts or [] if isinstance(p, dict) and str(p.get("name") or "").strip()]
            opt["items"], opt["direct_priced_items"] = [], []
            opt.setdefault("services", [])
    rule_notes = (order_service_options(result, tiers) + apply_golden_rules(job, quote, result)) if result.get("ready") else []
    if rule_notes:
        result["message"] = ((result.get("message") or "").strip() + " " + " ".join(rule_notes)).strip()
    result.setdefault("pricing_needed", [])
    result.setdefault("mike_question", "")
    return result


def generate_inspection_tip(job):
    fallback = "Start with the requested work, then check service and panel capacity, required protection, grounding, nearby wiring condition, and any related areas the client may not realize are affected."
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        return fallback
    try:
        response = OpenAI().responses.create(
            model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"),
            instructions="You are Caden, Power House Electrical Solutions' onsite sales assistant. Give one concise, practical inspection tip for an electrician. Focus on safety, related systems, useful client questions, and scope dependencies. Do not diagnose unseen conditions, invent code violations, mention prices, or pressure a sale. Keep it under 90 words.",
            input=f"Job title: {job.title}\nClient request: {job.description}\nWork address: {job.job_address}",
        )
        return response.output_text.strip() or fallback
    except Exception:
        app.logger.exception("Inspection tip generation failed")
        return fallback


def validate_direct_priced_item(quote, selection):
    name = str(selection.get("name", "")).strip()
    source = " ".join(str(selection.get("source_message", "")).split())
    user_messages = [" ".join(message.content.split()) for message in quote.messages if message.role == "user"]
    if not name or not source or source not in user_messages:
        raise ValueError(f'Direct pricing for "{name or "unnamed item"}" was not tied to an exact user message.')
    price = float(selection.get("material_unit_price", -1))
    labor = float(selection.get("labor_hours_per_unit", 0))
    quantity = float(selection.get("quantity", 0))
    stated_numbers = [float(value.replace(",", "")) for value in re.findall(r"(?<![A-Za-z])\d[\d,]*(?:\.\d+)?", source)]
    if price < 0 or quantity <= 0 or not any(abs(number - price) < .0001 for number in stated_numbers):
        raise ValueError(f'Direct material price for "{name}" was not explicitly stated in the supporting user message.')
    if labor < 0 or (labor > 0 and not any(abs(number - labor) < .0001 for number in stated_numbers)):
        raise ValueError(f'Direct labor time for "{name}" was not explicitly stated in the supporting user message.')
    if selection.get("create_in_price_sheet"):
        source_key = canonical_item_name(source)
        requested_save = ("pricing sheet" in source_key or "price sheet" in source_key or "catalog" in source_key) and any(word in source_key.split() for word in {"add", "create", "save"})
        if not requested_save:
            raise ValueError(f'Creating "{name}" in the Pricing Sheet requires an explicit add, create, or save request.')
    return name, quantity, price, labor


def remember_direct_pricing(agent, name, unit, price, labor, source):
    if agent is None:
        return
    fingerprint = f"{canonical_item_name(name)}|{unit}|{price:.4f}|{labor:.4f}"
    existing = AgentKnowledge.query.filter_by(agent_id=agent.id, category="User-supplied pricing").all()
    if any(fingerprint in entry.content for entry in existing):
        return
    content = f"PRICING_MEMORY:{fingerprint}\nAdministrator supplied: {name} at ${price:.2f}/{unit} with {labor:g} labor hours per unit. Supporting quote message: {source}"
    db.session.add(AgentKnowledge(agent=agent, title=f"Direct price — {name} — {datetime.utcnow().strftime('%Y-%m-%d')}", category="User-supplied pricing", content=content, active=True))


COUNT_IN_NAME = [
    re.compile(r"^\s*\(?(?:(?:qty\.?|quantity):?\s*(\d{1,4})|(\d{1,4})\s*(?:x|×|pcs?|ea\.?|each))\)?\s+(?=\S)", re.IGNORECASE),  # "12x lights", "qty 4 dimmers"
    re.compile(r"\s*[\(\[,-]?\s*(?:x|×|qty\.?:?|quantity:?)\s*(\d{1,4})\s*[\)\]]?\s*$", re.IGNORECASE),          # "lights x12", "lights (qty 12)"
    re.compile(r"\s*\(\s*(\d{1,4})\s*(?:x|×|pcs?|ea\.?|each)?\s*\)\s*$", re.IGNORECASE),                         # "lights (12)"
]


def count_from_name(name):
    """A quantity written into an item's name ("12x LED wafer lights", "LED wafer light x12", "bulbs (24)"):
    (the name without it, the count), else (name, None). Never reads a size or a rating ("6in", "20A", "14/2", "1200 lm")."""
    text = str(name or "")
    for pattern in COUNT_IN_NAME:
        found = pattern.search(text)
        if found:
            count = int(next(g for g in found.groups() if g))
            rest = (text[:found.start()] + text[found.end():]).strip(" ,-")
            if 1 < count <= 2000 and rest:
                return rest, float(count)
    return text, None


def fix_written_counts(option):
    """Every line of an option is charged for its own quantity: a line whose name carries a count ("12x lights") and a
    quantity of 1 takes that count (and the name loses it). Returns sentences for what changed."""
    notes = []
    lights = max([line.multiplier or 0 for line in option.lines if _looks_like_light(line) and not PER_LIGHT_PART.search(line.service_name or "")] or [0])
    for line in option.lines:
        name, count = count_from_name(line.service_name)
        if count and (line.multiplier or 0) <= 1 and 1 < count < lights and PER_LIGHT_PART.search(line.service_name or ""):
            line.multiplier = lights * count                       # "2x bulbs" with 12 lights: 2 for each light (12x brackets: 12)
            notes.append(f"{option.tier}: {line.service_name} is charged for {line.multiplier:g} ({count:g} for each of the {lights:g} lights; it was 1).")
        elif count and (line.multiplier or 0) <= 1:
            line.service_name = name[:180]; line.multiplier = count
            notes.append(f"{option.tier}: {name} is charged for {count:g} (the count in its name; it was 1).")
    return notes


def _missing_entry(value):
    """A missing item as (name, quantity, unit), from Caden's object or an older plain string."""
    if isinstance(value, dict):
        try:
            quantity = float(value.get("quantity") or 1)
        except (TypeError, ValueError):
            quantity = 1
        unit = value.get("unit") if value.get("unit") in {"ea", "ft", "roll", "box", "lb", "job"} else "ea"
        return str(value.get("name") or "").strip(), max(quantity, 0.01), unit
    return str(value or "").strip(), 1.0, "ea"


SCOPE_FILLER = {"supply", "install", "installation", "and", "of", "the", "a", "an", "new", "for", "with", "premium", "turnkey",
                "replace", "replacement", "upgrade", "professional", "custom", "complete", "full", "residential", "grade", "set", "kit"}


def _scope_words(name):
    words = re.findall(r"[a-z0-9]+", str(name or "").lower())
    return {w[:-1] if len(w) > 3 and w.endswith("s") else w for w in words if w not in SCOPE_FILLER}


def _same_scope(a, b):
    """Two line names that describe the same thing ("LED-compatible dimmer switch (kitchen)" and
    "Supply & install LED-compatible dimmer switches")."""
    if not a or not b:
        return False
    small, large = (a, b) if len(a) <= len(b) else (b, a)
    return len(small & large) / len(small) >= .75 and len(small) >= 2


def normalize_ai_options(option_data, tiers):
    """Caden's options in the required tier order, whatever came back. Returns (options, notes).
    A tier Caden left out gets a placeholder to finish; duplicate tiers are kept and noted."""
    notes = []
    by_tier, spare = {}, []
    for data in option_data or []:
        if not isinstance(data, dict):
            continue
        if data.get("tier") in tiers and data["tier"] not in by_tier:
            by_tier[data["tier"]] = data
        else:
            spare.append(data)
    options = []
    for tier in tiers:
        data = by_tier.get(tier) or (spare.pop(0) if spare else None)
        if data is None:
            data = {"title": f"{tier} option", "description": "Caden did not finish this option. Ask him to complete it, or edit it by hand.",
                    "bullets": [], "services": [], "items": [], "direct_priced_items": [],
                    "missing_services": [{"name": f"Finish the {tier} option", "quantity": 1, "unit": "job"}]}
            notes.append(f"The {tier} option was not finished; it is marked for you to complete.")
        options.append(dict(data, tier=tier))
    try:
        validate_ai_option_progression(options, tiers)
    except ValueError as error:
        notes.append(f"{error} You may want to adjust it before sending.")
    return options, notes


def apply_ai_quote_options(quote, option_data):
    """Save Caden's options on the draft. Never fails on content: anything that breaks a pricing rule becomes a
    line marked "pricing needed" (and a suggestion to confirm) instead of throwing the quote away.
    Returns (notes, suggestions): sentences for the office, and {name: Caden's suggested price} for unpriced lines."""
    option_data, notes = normalize_ai_options(option_data, quote_tiers(quote.option_count))
    service_lookup = {service.id: service for service in services_for(quote).all()}
    named = {row.get("price_item_id") for data in option_data for row in data.get("items", []) if isinstance(row, dict)}
    item_lookup = {item.id: item for item in PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.id.in_([i for i in named if isinstance(i, int)] or [0])).all()}
    caden = AiAgent.query.filter(db.func.lower(AiAgent.name) == "caden").first()
    created_catalog_items = {}
    suggestions = {}
    quote.options.clear()

    def pending(option, name, quantity=1.0, unit="ea", suggestion=None):
        name = re.sub(r"\s*\((?:direct[- ]?priced|estimated?|estimate only|pricing (?:pending|needed)|needs? pric(?:e|ing)|unpriced)\)", "", str(name or ""), flags=re.IGNORECASE).strip()
        bare, count = count_from_name(name)
        if count and quantity <= 1:
            name, quantity = bare, count
        option.lines.append(QuoteOptionService(service=None, service_name=name[:180] or "Item to price", example_quantity="Pricing pending",
                                               multiplier=quantity, unit_price=0, position=len(option.lines)))
        if suggestion:
            suggestions.setdefault(normalize_item_name(name), dict(suggestion, name=name, unit=unit))

    for position, data in enumerate(option_data):
        caden_beat()
        professional_bullets = [line for line in (professionalize_scope_bullet(bullet) for bullet in data.get("bullets", [])) if line]
        option = QuoteOption(tier=data["tier"], title=plain_terms(data.get("title") or f"{data['tier']} option"),
                             description=plain_terms(data.get("description") or ""), bullets_json=json.dumps(professional_bullets), position=position)
        for selection in data.get("services", []):
            service = service_lookup.get(selection.get("service_id"))
            try:
                multiplier = float(selection.get("multiplier", 0))
            except (TypeError, ValueError):
                multiplier = 0
            if service is None or multiplier <= 0:
                pending(option, f"Service #{selection.get('service_id')} (no longer in the library)", max(multiplier, 1))
                notes.append(f"{data['tier']}: a service Caden picked is not in the library; it is marked to price.")
                continue
            option.lines.append(QuoteOptionService(service=service, service_name=service.name, example_quantity=service.example_quantity, multiplier=multiplier, unit_price=service.example_total, material_unit_price=service.material_total, labor_hours_per_unit=service.labor_hours, labor_rate_snapshot=get_labor_rate(), position=len(option.lines)))
        for selection in data.get("items", []):
            price_item = item_lookup.get(selection.get("price_item_id"))
            try:
                quantity = float(selection.get("quantity", 0))
            except (TypeError, ValueError):
                quantity = 0
            if price_item is None or quantity <= 0:
                pending(option, f"Pricing Sheet item #{selection.get('price_item_id')} (not found)", max(quantity, 1))
                notes.append(f"{data['tier']}: a Pricing Sheet item Caden picked was not found; it is marked to price.")
                continue
            rate = get_labor_rate()
            option.lines.append(QuoteOptionService(service=None, price_item=price_item, service_name=price_item.name, example_quantity=f"1 {price_item.unit}", multiplier=quantity, unit_price=price_item.price + (price_item.labor_hours_per_unit * rate), material_unit_price=price_item.price, labor_hours_per_unit=price_item.labor_hours_per_unit, labor_rate_snapshot=rate, position=len(option.lines)))
        for selection in data.get("direct_priced_items", []):
            # Every price comes from the Pricing Sheet: an item with a price typed in the chat is listed to be matched to a
            # Pricing Sheet item (and found there at once when it clearly is one). Its typed figure is only kept as a hint.
            unit = selection.get("unit") if selection.get("unit") in {"ea", "ft", "roll", "box", "lb", "job"} else "ea"
            name = str(selection.get("name") or "Item to price").strip()
            try:
                quantity = max(float(selection.get("quantity") or 1), 0.01)
                suggested = {"suggested_material_price": max(float(selection.get("material_unit_price") or 0), 0),
                             "suggested_labor_hours": max(float(selection.get("labor_hours_per_unit") or 0), 0),
                             "reason": "The figure given in the chat; match the item to the Pricing Sheet."}
            except (TypeError, ValueError):
                quantity, suggested = 1.0, None
            pending(option, name, quantity, unit, suggested)
        for value in data.get("missing_services", []):
            name, quantity, unit = _missing_entry(value)
            if not name:
                continue
            key = _scope_words(name)
            if any(_same_scope(key, _scope_words(line.service_name)) for line in option.lines):
                continue                       # a restatement of something this option already has
            pending(option, name, quantity, unit)
        if not option.lines:
            pending(option, "Service library match needed")
        notes.extend(fix_written_counts(option))
        quote.options.append(option)
    # Parts are never matched to the Pricing Sheet automatically: the office picks each one (Needs a price shows likely matches)
    db.session.flush()                   # the new lines get their ids (and their Pricing Sheet links) before anything reads them
    notes.extend(apply_lighting_plan(quote))
    notes.extend(put_options_in_price_order(quote))
    return list(dict.fromkeys(notes)), suggestions


def tiers_out_of_order(quote):
    """The tiers that do not cost more than the one below them: [(lower option, higher option)]. Only once every option is
    priced (an option with a line to price has no real total yet)."""
    options = sorted(quote.options, key=lambda o: o.position)
    if len(options) < 2 or any(o.has_missing_price for o in options):
        return []
    return [(a, b) for a, b in zip(options, options[1:]) if b.total <= a.total]


app.jinja_env.globals["tiers_out_of_order"] = tiers_out_of_order


# 1.88.0 (the user, Dec 12, 2026): "for a material in the pricing sheet and on services ... a section for quote client facing wording ... if
# the ones being pulled from the materials are the same it will remove its own wording in place of our own ... when a service is added
# manually after the quote is generated it will add those client facing lines to the quote as well". A Service has many lines
# (Service.client_lines), a Pricing Sheet item one (PriceItem.client_line). Each source is put into an option once (QuoteOption.client_wording):
# a line the office then deletes from the option stays deleted.
WORDING_WEAK = {"a", "an", "and", "the", "of", "to", "for", "with", "in", "on", "at", "by", "or", "as", "is", "be", "all", "any", "per",
                "new", "existing", "whole", "home", "house", "residential", "commercial", "electrical", "electric", "system", "service",
                "professional", "install", "installs", "installed", "installation", "instal", "provide", "provided", "supply", "complete",
                "includ", "including", "included", "furnish", "replace", "replacement", "upgrade", "your", "our", "this", "that", "ea"}
WORDING_SHARE = .5         # of a Caden line's own words found in the office's line or what it is named


WORDING_SAME = {"spd": "spd surge protective device", "tvss": "tvss surge protective device", "ats": "ats automatic transfer switch",
                "gfci": "gfci ground fault", "gfi": "gfi ground fault", "afci": "afci arc fault", "evse": "evse ev charger", "ev": "ev charger"}


def wording_words(text):
    """A line's telling words, each cut to its first five letters so protector/protection and surge/surges compare; a trade short form
    (SPD, ATS, GFCI …) also counts as what it stands for."""
    found = set()
    words = re.findall(r"[a-z][a-z0-9]*", str(text or "").casefold())
    for word in [w for word in words for w in WORDING_SAME.get(word, word).split()]:
        if word in WORDING_WEAK or len(word) < 2:
            continue
        stem = word_stem(word)[:5]
        if stem not in WORDING_WEAK:
            found.add(stem)
    return found


def wording_matches(bullet, ours, name=""):
    """Whether a line Caden wrote says the same thing as the office's line (or names the Service / item it came from)."""
    said = wording_words(bullet)
    if not said:
        return False
    shared = said & (wording_words(ours) | wording_words(name))
    return bool(shared) and len(shared) / len(said) >= WORDING_SHARE


def wording_sources(option):
    """[(key, name, lines)] in the option's line order: each Service line's Service, the Pricing Sheet items of its parts, and each Pricing
    Sheet line's item, where the office wrote client-facing wording."""
    rows, item_ids = [], []
    for line in option.lines:
        if line.service_id and line.service:
            rows.append(("s:%d" % line.service_id, line.service.name, line.service.client_lines))
            for part in line.part_rows:
                if part.get("item_id"):
                    rows.append(("i:%d" % part["item_id"], part.get("name") or "", None)); item_ids.append(part["item_id"])
        elif line.price_item_id:
            rows.append(("i:%d" % line.price_item_id, line.service_name, None)); item_ids.append(line.price_item_id)
    worded = {}
    if item_ids:
        worded = {i: (n, t) for i, n, t in db.session.query(PriceItem.id, PriceItem.name, PriceItem.client_line)
                  .filter(PriceItem.id.in_(set(item_ids)), PriceItem.client_line != "").all()}
    found, seen = [], set()
    for key, name, lines in rows:
        if lines is None:
            item = worded.get(int(key[2:]))
            lines = [item[1].strip()] if item and item[1].strip() else []
            name = item[0] if item else name
        if lines and key not in seen:
            seen.add(key); found.append((key, name, lines))
    return found


def apply_client_wording(quote):
    """Put the office's wording into each option of a draft: a line Caden wrote that says the same thing is replaced by it (others like it are
    taken out), else it is added at the end. Each Service / item is done once per option. Returns how many lines went in."""
    added = 0
    for option in quote.options:
        sources = wording_sources(option)
        state = option.client_wording
        new = [row for row in sources if row[0] not in state["sources"]]
        if not new:
            continue
        bullets = list(option.bullets)
        ours = {canonical_item_name(t) for t in state["lines"]}
        for key, name, lines in new:
            state["sources"].append(key)
            for text in lines:
                text = " ".join(text.split())
                key_text = canonical_item_name(text)
                if key_text in ours or key_text in {canonical_item_name(b) for b in bullets}:
                    ours.add(key_text)
                    continue
                same = [i for i, b in enumerate(bullets) if canonical_item_name(b) not in ours and "craftsmanship warrant" not in b.lower()
                        and wording_matches(b, text, name)]
                if same:
                    bullets[same[0]] = text
                    for i in reversed(same[1:]):
                        del bullets[i]
                else:
                    bullets.append(text)
                ours.add(key_text); state["lines"].append(text); added += 1
        option.bullets_json = json.dumps(bullets)
        option.client_wording_json = json.dumps(state)
    return added


def put_options_in_price_order(quote):
    """The first tier always costs the least and the last tier the most: when every option is priced and they are out of order, the
    options are re-ordered by total so the cheaper scope carries the lower tier name. Returns a sentence when it moved them.
    1.88.0: every change to a draft's lines comes through here, so the office's client-facing wording is put in first."""
    if quote.status == "draft":
        apply_client_wording(quote)
    if not tiers_out_of_order(quote):
        return []
    options = sorted(quote.options, key=lambda o: o.position)
    names = [o.tier for o in options]
    ordered = sorted(options, key=lambda o: o.total)
    before = {o.id or id(o): o.tier for o in options}
    for position, (option, tier) in enumerate(zip(ordered, names)):
        option.tier = tier; option.position = position
    moved = [f"{o.title} is now {o.tier}" for o in ordered if before[o.id or id(o)] != o.tier]
    same = [(a.tier, b.tier) for a, b in zip(ordered, ordered[1:]) if abs(a.total - b.total) < 0.005]
    return ([f"Tiers put in price order (every tier costs more than the one below): {'; '.join(moved)}."] if moved else []) + \
        [f"{a} and {b} cost the same: give {b} a real upgrade." for a, b in same]


# ---------------- Lighting layouts on a quote ----------------
# The room (length x width x ceiling, its use) is set on the quote; lighting.py works out, for every light on the Pricing
# Sheet with known lumens, how many the room needs and where they go. Caden picks one light per option from that list and
# the count is the layout's, never his own; each option keeps its layout for the 3D view.
LIGHT_WORDS = ("light", "led", "lamp", "fixture", "downlight", "wafer", "recessed", "troffer", "panel light", "high bay", "highbay",
               "flush mount", "pendant", "sconce", "strip", "canless", "can light", "retrofit", "flood")


NOT_A_LIGHT = re.compile(r"\b(switch|dimmer|sensor|occupancy|timer|driver|transformer|receptacle|outlet|breaker|wire|cable|box|bracket|"
                         r"cover|plate|bulb socket|photocell|controller|remote|connector)\b", re.IGNORECASE)


def lighting_fixtures():
    """Every active Pricing Sheet item with known lumens (typed, or stated in its name), Unconfirmed included."""
    rows = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.price > 0,
                                  db.or_(PriceItem.lumens > 0, PriceItem.name.ilike("%lm%"), PriceItem.name.ilike("%lumen%"))).all()
    found = []
    for item in rows:
        lumens = item.light_lumens
        if lumens:
            found.append({"id": item.id, "name": item.name, "lumens": lumens, "price": item.price, "labor": item.labor_hours_per_unit,
                          "image": item.image_path, "unconfirmed": item.category == UNCONFIRMED})
    return found


def lights_without_lumens(limit=30):
    """Pricing Sheet items that look like lights but have no lumens yet (so they cannot be laid out)."""
    rows = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.lumens.is_(None), PriceItem.category != UNCONFIRMED,
                                  db.or_(PriceItem.category.ilike("%light%"), *[PriceItem.name.ilike(f"%{w}%") for w in LIGHT_WORDS])).order_by(PriceItem.name).limit(200).all()
    return [item for item in rows if not item.light_lumens and not NOT_A_LIGHT.search(item.name)][:limit]


def lighting_plans_for(quote):
    room = getattr(quote, "lighting_room", None)
    if not room:
        return (None, [])
    plans = lighting.plans(room, lighting_fixtures())
    add_installed_costs(plans, room)
    return (room, plans)


def add_installed_costs(plans, room):
    """Each layout's installed cost (plan["installed"]): the lights, their labor at the company rate, and the cable and a
    connector for every light. A cheap light that needs 100 fixtures can cost more than a better one that needs 12."""
    rate = get_labor_rate()
    wiring = lighting_wiring(room)
    cable = lighting_wire_item() if wiring["method"] == "NM" else _sheet_item_with(wiring["words"], also=("14/2",), unit_ft=True)
    connector = _sheet_item_with(wiring["connector_words"], also=("connector",))
    per_ft = (cable.price + cable.labor_hours_per_unit * rate) if cable else 0
    per_conn = (connector.price + connector.labor_hours_per_unit * rate) if connector else 0
    for plan in plans:
        feet = lighting.wire_run(plan, room)["feet"]
        plan["installed"] = round(plan["material"] + plan["labor_hours"] * rate + feet * per_ft + (plan["count"] + 1) * per_conn, 2)
    plans.sort(key=lambda plan: (plan["installed"], plan["count"]))
    return plans


def lighting_picks(plans, count):
    """A light from the layout for each of `count` options, lowest tier first: lights that reach the room's target (RAB first
    when there are any), from the most economical up, spread so the tiers differ. Without one that reaches it: the brightest."""
    good = [plan for plan in plans if plan["footcandles"] >= plan["target"] * 0.95] or sorted(plans, key=lambda p: -p["footcandles"])[:3]
    good = [plan for plan in good if "rab" in plan["name"].lower()] or good
    good = sorted(good, key=lambda plan: (plan.get("installed", plan["material"]), plan["count"]))     # by what it costs installed
    if not good or count <= 0:
        return []
    if count == 1 or len(good) == 1:
        return [good[0]] * count
    return [good[round(i * (len(good) - 1) / (count - 1))] for i in range(count)]


def _looks_like_light(line):
    name = line.service_name or ""
    return any(word in name.lower() for word in LIGHT_WORDS) and not NOT_A_LIGHT.search(name)


def apply_lighting_plan(quote):
    """Every option gets its own lighting layout (its light, how many, where they go) for its own 3D view. Caden's light
    keeps its place with the layout's count; an option without a light that can be laid out gets one from the layout."""
    room, plans = lighting_plans_for(quote)
    if not room:
        return []
    by_item = {plan["id"]: plan for plan in plans}
    options = list(quote.options)
    picks = lighting_picks(plans, len(options))
    rate = get_labor_rate()
    notes = []
    for index, option in enumerate(options):
        option.lighting_json = ""
        line = next((line for line in option.lines if line.price_item_id in by_item), None)
        if line is not None:
            plan = by_item[line.price_item_id]
        else:
            line = next((line for line in option.lines if line.is_missing and lighting.lumens_from_name(line.service_name)), None)
            if line is not None:            # a light Caden recommends that is not on the sheet: laid out from the lumens in its name
                plan = lighting.layout(lighting.lumens_from_name(line.service_name), room)
                plan.update({"name": line.service_name, "lumens": lighting.lumens_from_name(line.service_name), "image": ""})
            elif picks:                     # no light the layout knows: the layout's own pick for this tier
                plan = picks[index]
                item = db.session.get(PriceItem, plan["id"])
                line = next((line for line in option.lines if _looks_like_light(line)), None)
                if line is not None:
                    notes.append(f"{option.tier}: {line.service_name} has no lumens on the Pricing Sheet, so it can't be laid out; "
                                 f"used {item.name} ({plan['lumens']:,.0f} lm) instead.")
                    price_line_from_item(line, item)
                else:
                    line = QuoteOptionService(service=None, price_item=item, service_name=item.name, example_quantity=f"1 {item.unit}", multiplier=plan["count"],
                                              unit_price=item.price + item.labor_hours_per_unit * rate, material_unit_price=item.price,
                                              labor_hours_per_unit=item.labor_hours_per_unit, labor_rate_snapshot=rate, position=len(option.lines))
                    option.lines.append(line)
                    notes.append(f"{option.tier}: added {plan['count']} × {item.name} for the lighting layout.")
            else:
                continue
        if line.multiplier != plan["count"]:
            if line.multiplier:
                notes.append(f"{option.tier}: {line.service_name} set to {plan['count']} (the layout for {room['name']}; Caden had {line.multiplier:g}).")
            line.multiplier = plan["count"]
        notes.extend(per_light_parts(option, line, plan["count"]))
        wire = lighting.wire_run(plan, room)
        wiring = lighting_wiring(room)
        notes.extend(wire_for_lighting(option, wire["feet"], rate, wiring))
        notes.extend(connectors_for_lighting(option, plan["count"], wiring, rate))
        option.lighting_json = json.dumps({"room": room, "fixture": plan["name"], "shape": room.get("shape", "rect"), "lumens": plan["lumens"], "count": plan["count"],
                                           "rows": plan["rows"], "cols": plan["cols"], "positions": plan["positions"], "spacing": plan["spacing"],
                                           "footcandles": plan["footcandles"], "target": plan["target"], "image": plan["image"], "wire_feet": wire["feet"],
                                           "wiring": wiring["method"]})
    return notes


PER_LIGHT_PART = re.compile(r"\b(bulbs?|lamps?|trims?|baffles?|retrofit kits?|can housings?|housings?|remodel cans?|new construction cans?|"
                            r"mounting brackets?|wafer brackets?|junction box(?:es)?|j-?box(?:es)?|drivers?)\b", re.IGNORECASE)
PER_EACH = re.compile(r"(\d{1,2})\s*(?:x|×)?\s*(?:bulbs?|lamps?)?\s*(?:per|each|/)\s*(?:light|fixture|can|lamp)|(\d{1,2})\s*(?:x|×)\s*(?:bulbs?|lamps?)", re.IGNORECASE)


def per_light_parts(option, light, count):
    """Parts that go with every light (bulbs, trims, housings, brackets, boxes) are charged for every light: at least the
    light count, times how many each light takes when the name says ("2x bulbs", "2 per fixture")."""
    notes = []
    for line in option.lines:
        if line is light or not PER_LIGHT_PART.search(line.service_name or "") or lighting.lumens_from_name(line.service_name or "") \
                or WIRE_LINE.search(line.service_name or ""):
            continue
        each = PER_EACH.search(line.service_name or "")
        per = int(next(g for g in each.groups() if g)) if each else 1
        wanted = count * max(per, 1)
        if (line.multiplier or 0) < wanted:
            before = line.multiplier or 0
            line.multiplier = wanted
            notes.append(f"{option.tier}: {line.service_name} set to {wanted:g} ({per} for each of the {count} lights; was {before:g}).")
    return notes


WIRE_LINE = re.compile(r"(\b\d{1,2}\s*/\s*[23]\b|romex|\bnm-?b\b|\bwire\b|\bwiring\b|\bcable\b)", re.IGNORECASE)
NOT_WIRE = re.compile(r"\b(wireless|nut|nuts|connector|staple|strap|tie|clamp|labor only)\b", re.IGNORECASE)
LIGHTING_WIRE_NAME = "14/2 NM-B wire (Romex)"


def lighting_wire_item():
    """The cable new lights are wired with: a 14/2 NM-B (Romex) by the foot on the Pricing Sheet, confirmed items first."""
    rows = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.price > 0, PriceItem.name.ilike("%14/2%")).all()
    rows = [item for item in rows if not NOT_WIRE.search(item.name)]
    rows.sort(key=lambda item: (item.unit.lower() not in ("ft", "foot", "feet"), item.category == UNCONFIRMED,
                                not re.search(r"romex|nm-?b", item.name, re.IGNORECASE), item.price))
    return rows[0] if rows else None


COMMERCIAL_ROOMS = {"commercial_office", "retail", "classroom", "warehouse"}
WIRING = {
    "NM": {"cable": "14/2 NM-B wire (Romex)", "words": ("nm", "romex"), "connector": "3/8in NM cable connector (Romex connector)", "connector_words": ("nm", "romex"),
           "why": "dry interior of a home: NM-B (Romex)"},
    "MC": {"cable": "14/2 MC cable", "words": ("mc",), "connector": "3/8in MC cable connector", "connector_words": ("mc",),
           "why": "commercial space: MC cable"},
    "UF": {"cable": "14/2 UF-B cable", "words": ("uf",), "connector": "1/2in watertight UF cable connector", "connector_words": ("uf", "watertight", "liquid"),
           "why": "outdoors / damp location: UF-B, never NM"},
}


def lighting_wiring(room):
    """How a room's lights are wired: UF-B outdoors, MC in commercial spaces, NM-B (Romex) in a home's dry interior."""
    kind = room.get("type") if room else ""
    return dict(WIRING["UF" if kind == "exterior" else "MC" if kind in COMMERCIAL_ROOMS else "NM"], method="UF" if kind == "exterior" else "MC" if kind in COMMERCIAL_ROOMS else "NM")


def _sheet_item_with(words, also=(), unit_ft=False):
    """The Pricing Sheet item whose name holds one of `words` (and every one of `also`): confirmed, then cheapest."""
    query = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.price > 0, db.or_(*[PriceItem.name.ilike(f"%{w}%") for w in words]))
    for word in also:
        query = query.filter(PriceItem.name.ilike(f"%{word}%"))
    rows = [item for item in query.limit(200).all()
            if any(re.search(r"\b" + re.escape(w) + r"\b", item.name, re.IGNORECASE) for w in words)]
    rows.sort(key=lambda item: (unit_ft and item.unit.lower() not in ("ft", "foot", "feet"), item.category == UNCONFIRMED, item.price))
    return rows[0] if rows else None


def connectors_for_lighting(option, count, wiring, rate):
    """A cable connector where the cable enters every light's junction box and the switch box (count + 1), as a material
    with its labor. A connector line already there takes at least that many."""
    wanted = int(count) + 1
    line = next((line for line in option.lines if re.search(r"\bconnectors?\b", line.service_name or "", re.IGNORECASE)
                 and re.search(r"cable|romex|nm|mc|uf|watertight", line.service_name or "", re.IGNORECASE)), None)
    if line is not None:
        if (line.multiplier or 0) < wanted:
            before = line.multiplier or 0
            line.multiplier = wanted
            return [f"{option.tier}: {line.service_name} set to {wanted} (one at each light and the switch; was {before:g})."]
        return []
    item = _sheet_item_with(wiring["connector_words"], also=("connector",))
    if item is not None:
        option.lines.append(QuoteOptionService(service=None, price_item=item, service_name=item.name, example_quantity=f"1 {item.unit}", multiplier=wanted,
                                               unit_price=item.price + item.labor_hours_per_unit * rate, material_unit_price=item.price,
                                               labor_hours_per_unit=item.labor_hours_per_unit, labor_rate_snapshot=rate, position=len(option.lines)))
        return [f"{option.tier}: added {wanted} × {item.name} (one at each light and the switch)."]
    option.lines.append(QuoteOptionService(service=None, service_name=wiring["connector"], example_quantity="Pricing pending",
                                           multiplier=wanted, unit_price=0, position=len(option.lines)))
    return [f"{option.tier}: added {wanted} × {wiring['connector']} (one at each light and the switch); it needs a price."]


def lighting_scope_note(quote):
    """The LIGHTING_LAYOUT block for the scope step: the room, the lights that can be laid out, how many of each and the
    cable each layout takes, and the wiring method for the room. '' when the quote has no room."""
    room = getattr(quote, "lighting_room", None)
    if not room:
        return ""
    room, plans = lighting_plans_for(quote)
    wiring = lighting_wiring(room)
    rows = [{"light": plan["name"], "lumens_each": plan["lumens"], "quantity": plan["count"], "footcandles": plan["footcandles"],
             "cable_feet": lighting.wire_run(plan, room)["feet"], "installed_cost": plan.get("installed")} for plan in lighting_shortlist(plans)]
    size = f"{room['length']:g} ft round" if room.get("shape") == "circle" else f"{room['length']:g} x {room['width']:g} ft"
    return f"""LIGHTING_LAYOUT for {room['name']} ({size}, {room['height']:g} ft ceiling, {room['type_label']}, target {room['target']:g} fc):
{json.dumps(rows) if rows else "No light on the Pricing Sheet has known lumens yet."}
Wiring method for this room: {wiring['why']} ({wiring['cable']}), with a {wiring['connector']} at every light and the switch box.
Each option uses one light from the layout at exactly its quantity, with its cable_feet of cable."""


def wire_for_lighting(option, feet, rate, wiring=None):
    """A lighting layout means rewiring: the option carries the cable for its lights, as many feet as the layout needs
    (lighting.wire_run), as a material with its labor. A wire line Caden already put in takes the layout's footage."""
    if feet <= 0:
        return []
    line = next((line for line in option.lines if WIRE_LINE.search(line.service_name or "") and not NOT_WIRE.search(line.service_name or "")), None)
    if line is not None and wiring and wiring.get("method") in ("UF", "MC") and re.search(r"\b(nm-?b?|romex)\b", line.service_name or "", re.IGNORECASE):
        return [f"{option.tier}: {line.service_name} is NM (Romex), but this room calls for {wiring['why']}: change it to {wiring['cable']}."]
    if line is not None:
        if abs(line.multiplier - feet) < 0.5:
            return []
        before = line.multiplier
        line.multiplier = feet
        return [f"{option.tier}: {line.service_name} set to {feet} ft for the lighting layout's wiring (was {before:g})."]
    wiring = wiring or WIRING["NM"]
    item = lighting_wire_item() if wiring is WIRING["NM"] or wiring.get("method") == "NM" else _sheet_item_with(wiring["words"], also=("14/2",), unit_ft=True)
    if item is not None:
        option.lines.append(QuoteOptionService(service=None, price_item=item, service_name=item.name, example_quantity=f"1 {item.unit}", multiplier=feet,
                                               unit_price=item.price + item.labor_hours_per_unit * rate, material_unit_price=item.price,
                                               labor_hours_per_unit=item.labor_hours_per_unit, labor_rate_snapshot=rate, position=len(option.lines)))
        return [f"{option.tier}: added {feet} ft of {item.name} to wire the lights."]
    option.lines.append(QuoteOptionService(service=None, service_name=wiring["cable"], example_quantity="Pricing pending",
                                           multiplier=feet, unit_price=0, position=len(option.lines)))
    return [f"{option.tier}: added {feet} ft of {wiring['cable']} to wire the lights ({wiring['why']}); it is not on the Pricing Sheet yet, so it needs a price."]


LIGHTING_SHORTLIST = 15


def lighting_shortlist(plans):
    """The lights Caden is shown: those that reach the room's target (RAB first, then by cost), at most LIGHTING_SHORTLIST;
    when none reaches it, the brightest few. A shorter list keeps the quote quick to build."""
    good = [plan for plan in plans if plan["footcandles"] >= plan["target"] * 0.95]
    if not good:
        return sorted(plans, key=lambda plan: -plan["footcandles"])[:5]
    good.sort(key=lambda plan: ("rab" not in plan["name"].lower(), plan.get("installed", plan["material"]), plan["count"]))
    return good[:LIGHTING_SHORTLIST]


def lighting_prompt(quote):
    """The LIGHTING_PLAN block for Caden, or ''."""
    room, plans = lighting_plans_for(quote)
    if not room:
        return ""
    rows = [{"price_item_id": plan["id"], "light": plan["name"], "lumens_each": plan["lumens"], "quantity": plan["count"],
             "layout": "rings" if plan["shape"] == "circle" else f"{plan['rows']} x {plan['cols']} grid", "footcandles": plan["footcandles"], "material_cost": plan["material"],
             "installed_cost": plan.get("installed", plan["material"]),
             "unconfirmed": plan["unconfirmed"]} for plan in lighting_shortlist(plans)]
    size = f"{room['length']:g} ft round" if room.get("shape") == "circle" else f"{room['length']:g} x {room['width']:g} ft"
    return f"""LIGHTING_PLAN for {room['name']} ({size}, {room['height']:g} ft ceiling, {room['type_label']},
target {room['target']:g} foot-candles average, worked out with the lumen method):
{json.dumps(rows) if rows else "No light on the Pricing Sheet has known lumens yet: say so, and put the lights in missing_services."}
Lighting rule: for this room's general lighting, every option uses exactly ONE light from LIGHTING_PLAN, in items, with its
price_item_id and exactly its quantity (the quantity is the layout's, not yours). Make the options differ the way a client would
choose: lower tiers the most economical light that meets the target, higher tiers better lights (higher output for fewer
fixtures, slimmer or premium trims, dimmable, better color) or more light; pick by installed_cost (lights, labor, cable): a cheap
light that needs many fixtures can cost more installed than a better one that needs few, and each tier must cost more than the one
below it. Never pick a light whose footcandles fall short of
the target. Add the switching and dimmers as usual. The app adds the cable for these lights itself (its footage worked out
from the layout), so put at most one wire line for them; its quantity is set to the layout's footage. Say in the option description how many lights and how bright.
We use RAB lighting for almost everything (sold through Cooper): prefer RAB lights on LIGHTING_PLAN. When the right light for a
tier is not on LIGHTING_PLAN (often a RAB part not on the Pricing Sheet yet), put it in missing_services named with its RAB
part number and its lumens, for example "RAB SLIM6 6in LED wafer 1200 lm": it is listed at the top of the quote to be priced, and
the app lays it out and sets its quantity from those lumens. Never invent a lumen figure: use the maker's.
The room is known and the app does the layout, so never ask about the number of lights, their spacing or which light to use:
set ready to true and build every option now, stating any assumption in its description. Each option is drawn in 3D with its own lights.
"""


def set_lighting_room_from_words(quote, texts):
    """Lighting layout ticked: read the room from the newest text that gives one (the message, earlier messages, the job).
    Saves it on the quote. Returns (found, a sentence saying what was read when it changed)."""
    for text in texts:
        values, assumed = lighting.parse_room(text)
        if values:
            room = lighting.read_room(values)
            changed = quote.lighting_room != room
            quote.lighting_json = json.dumps(room)
            db.session.flush()
            if not changed:
                return True, ""
            size = f"{room['length']:g} ft round" if room["shape"] == "circle" else f"{room['length']:g} × {room['width']:g} ft"
            return True, (f"Lighting layout: {room['name']}, {size}, {room['height']:g} ft ceiling, {room['type_label'].lower()} "
                          f"({room['target']:g} foot-candles)" + (f". I assumed {' and '.join(assumed)}; say so if that's wrong." if assumed else "."))
    return False, ""


# ---------------- Pricing Sheet matching for quote lines ----------------
# Every quote price comes from the Pricing Sheet (Unconfirmed items included) or a Service. An item Caden names without
# linking it is looked up here: a clear match is priced from the sheet at once, near matches are offered with one click,
# and Caden's own figure stays a hint that is never used unless someone types it.
SHEET_AUTO_SCORE = 0.86          # a match this strong (with every size agreeing) is used without asking
SHEET_OFFER_SCORE = 0.45         # anything at least this close is offered
MATCH_WORD_FILLER = SCOPE_FILLER | {"pricing", "pending", "needed", "item", "items", "material", "materials", "labor", "per", "each",
                                    "ea", "ft", "foot", "feet", "inch", "in", "piece", "pc", "pcs", "pack", "box", "roll", "to", "on", "at"}


def _match_tokens(name):
    text = str(name or "").lower().replace('"', " in ").replace("’", "'")
    return re.findall(r"[a-z0-9]+(?:[./-][a-z0-9]+)*", text)


def _sizes(tokens):
    """Tokens that carry a size or rating (20a, 12/2, 1-1/4, 200a, 50ft): these must agree for a match to count."""
    return {t for t in tokens if re.search(r"\d", t)}


def sheet_matches(name, limit=3):
    """Pricing Sheet items (active, Unconfirmed included) that could be this item: [(score, item)], best first."""
    caden_beat()                     # a long search during a build still counts as working
    tokens = _match_tokens(name)
    words = [t for t in tokens if t not in MATCH_WORD_FILLER and len(t) > 1]
    if not words:
        return []
    part_keys = {canonical_part_number(t) for t in words if re.search(r"[a-z]", t) and re.search(r"\d", t) and len(canonical_part_number(t)) >= 5}
    distinctive = sorted(set(words), key=lambda w: (-len(w), w))[:3]
    query = PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.price > 0, PriceItem.category != UNCONFIRMED)
    hits = sum(db.case((PriceItem.name.ilike(f"%{w}%"), 1), else_=0) for w in set(words[:8]))   # items holding more of the words first
    rows = query.filter(db.or_(*[PriceItem.name.ilike(f"%{w}%") for w in distinctive],
                               *[PriceItem.cooper_part_number.ilike(f"%{w}%") for w in distinctive])
                        ).order_by(hits.desc(), PriceItem.category == UNCONFIRMED, PriceItem.id).limit(400).all()
    want_words, want_sizes = set(words), _sizes(words)
    want_canon = canonical_item_name(name)
    scored = []
    for item in rows:
        if part_keys and canonical_part_number(item.cooper_part_number) in part_keys:
            scored.append((1.0, item)); continue
        have = [t for t in _match_tokens(item.name) if t not in MATCH_WORD_FILLER and len(t) > 1]
        have_words = set(have)
        shared = len(want_words & have_words)
        contained = shared / max(len(want_words), 1)              # how much of what was asked for the sheet item has
        overlap = shared / max(len(want_words | have_words), 1)
        if 0.5 * contained + 0.25 * overlap + 0.25 < SHEET_OFFER_SCORE:
            continue                                              # can't reach an offer even with identical spelling: skip the slow part
        matcher = SequenceMatcher(None, want_canon, canonical_item_name(item.name))
        ratio = matcher.ratio() if 0.5 * contained + 0.25 * overlap + 0.25 * matcher.quick_ratio() >= SHEET_OFFER_SCORE else 0.0
        score = 0.5 * contained + 0.25 * overlap + 0.25 * ratio
        if want_sizes and not want_sizes <= _sizes(have):
            score = min(score, SHEET_AUTO_SCORE - 0.01) * 0.75          # a different size is never the same item
        if score >= SHEET_OFFER_SCORE:
            scored.append((round(score, 3), item))
    scored.sort(key=lambda row: (-row[0], row[1].category == UNCONFIRMED, row[1].name))
    return scored[:limit]


def price_line_from_item(line, item):
    """Point a quote line at a Pricing Sheet item, at the sheet's price and labor."""
    rate = get_labor_rate()
    line.service = None; line.price_item = item; line.manual_priced = False
    line.service_name = item.name; line.example_quantity = f"1 {item.unit}"
    line.material_unit_price = item.price; line.labor_hours_per_unit = item.labor_hours_per_unit
    line.labor_rate_snapshot = rate; line.unit_price = item.price + item.labor_hours_per_unit * rate


def price_missing_from_sheet(quote):
    """Price every unpriced line that clearly matches one Pricing Sheet item. Returns [(asked name, item)] used."""
    used = []
    for option in quote.options:
        for line in option.lines:
            if not line.is_missing:
                continue
            matches = sheet_matches(line.service_name, limit=2)
            if not matches or matches[0][0] < SHEET_AUTO_SCORE:
                continue
            if len(matches) > 1 and matches[1][0] >= SHEET_AUTO_SCORE and matches[1][1].price != matches[0][1].price:
                continue                       # two strong matches at different prices: a person picks
            asked = line.service_name
            price_line_from_item(line, matches[0][1])
            used.append((asked, matches[0][1]))
    return used


def sheet_found_note(used):
    if not used:
        return ""
    names = sorted({item.name for _, item in used})
    unconfirmed = sorted({item.name for _, item in used if item.category == UNCONFIRMED})
    return (f"Found on the Pricing Sheet and priced from it: {', '.join(names[:8])}{' and more' if len(names) > 8 else ''}."
            + (f" Unconfirmed (from Cooper's catalog): {', '.join(unconfirmed[:6])}; confirm them on the quote when they look right." if unconfirmed else ""))


def remember_pricing_suggestions(quote, ai_suggestions, line_suggestions):
    """Keep Caden's suggested prices on the draft, by item name, for the "Needs a price" panel."""
    saved = quote.pricing_needed
    for row in (ai_suggestions or []):
        if isinstance(row, dict) and str(row.get("name") or "").strip():
            saved[normalize_item_name(row["name"])] = {k: row.get(k) for k in ("name", "unit", "suggested_material_price", "suggested_labor_hours", "reason")}
    for key, row in (line_suggestions or {}).items():
        saved.setdefault(key, row)
    quote.pricing_needed_json = json.dumps(saved)


def quote_ready_summary(quote, notes=()):
    """What Caden says after building the options: what needs a price, and anything to look at."""
    rows = pricing_needed_rows(quote)
    parts = []
    if rows:
        names = ", ".join(row["name"] for row in rows[:6]) + (" and more" if len(rows) > 6 else "")
        on_sheet = sum(1 for row in rows if row["candidates"])
        parts.append(f"All {quote.option_count} options are built. {len(rows)} item{'s are' if len(rows) != 1 else ' is'} not priced from the Pricing Sheet yet: {names}. "
                     + (f"{on_sheet} of them have a likely Pricing Sheet match at the top of the draft: press Use this. " if on_sheet else "")
                     + "Any figure I gave is only my guess, a hint: every price comes from the Pricing Sheet, so match each item there (or add it to the Pricing Sheet first).")
    for note in notes:
        parts.append("• " + note)
    return "\n\n".join(parts)


def pricing_needed_rows(quote, groups=None):
    """Every unpriced item on the draft, once, with Caden's suggestion when he made one."""
    saved = quote.pricing_needed
    rows = []
    for group in (build_missing_quote_groups(quote) if groups is None else groups):
        key = normalize_item_name(group["name"])
        suggestion = saved.get(key) or next((row for other, row in saved.items() if similar(other, key, .82) >= .82), {})
        quantities = sorted({line.multiplier for line in group["lines"]})
        candidates = [{"id": item.id, "name": item.name, "price": item.price, "unit": item.unit, "labor": item.labor_hours_per_unit,
                       "unconfirmed": item.category == UNCONFIRMED, "part": item.cooper_part_number,
                       "image": url_for("static", filename=item.image_path) if item.image_path else ""}
                      for item in (group.get("suggested_items") or [])[:3]]
        rows.append({"key": group["key"], "name": group["name"], "tiers": group["tiers"], "lines": len(group["lines"]), "candidates": candidates,
                     "pending": bool(group.get("matches_pending")),
                     "quantities": quantities, "quantity_text": " / ".join("%g" % q for q in quantities), "unit": suggestion.get("unit") or "ea",
                     "material": suggestion.get("suggested_material_price"), "labor": suggestion.get("suggested_labor_hours"),
                     "reason": suggestion.get("reason") or ""})
    rows.sort(key=lambda row: not row["candidates"])            # the ones the Pricing Sheet can price first
    return rows


def after_caden_build(quote, result):
    """After Caden's options are saved: keep how he worked the job out, his peer review and which model answered.
    (Mike's labor times are asked for after this is committed: fill_labor_suggestions.) Never raises."""
    try:
        if isinstance(result.get("scope"), dict):
            quote.scope_json = json.dumps(result["scope"])
        quote.review_json = json.dumps(result["review"]) if isinstance(result.get("review"), dict) else ""
        save_model_used()
        apply_client_wording(quote)                       # 1.88.0: the office's wording over Caden's (after the golden rules and lights)
    except Exception:  # noqa: BLE001
        app.logger.exception("Saving Caden's scope and review failed")


def fill_labor_suggestions(quote):
    """Mike suggests a time for every item on the draft with 0 hr, so it opens with them filled in (accept or edit).
    Everything is committed BEFORE Mike is asked, so no page waits on the database while he thinks. Never raises."""
    try:
        db.session.commit()
        ask = [row["item"] for row in zero_labor_items(quote) if str(row["item"].id) not in quote.labor_suggestions]
        if not ask or not os.environ.get("OPENAI_API_KEY"):
            return
        found = mike_labor_suggestions(ask)
        saved = quote.labor_suggestions
        for item_id, row in found.items():
            saved[str(item_id)] = row
        quote.labor_suggest_json = json.dumps(saved)
        apply_labor_suggestions(quote)
        db.session.commit()
    except Exception:  # noqa: BLE001
        db.session.rollback()
        app.logger.exception("Mike's labor suggestions after a build failed")


def apply_labor_suggestions(quote):
    """Mike's time goes straight onto every line of this draft whose part has no labor time (on the line and on the Pricing
    Sheet), and onto the Pricing Sheet item (only while it has none), so the next quote is never asked again: no Accept.
    Returns the lines changed. Never commits."""
    saved, changed = quote.labor_suggestions, []
    if quote.status != "draft" or not saved:
        return changed
    for option in quote.options:
        for line in option.lines:
            item = line.price_item if line.price_item_id else None
            said = saved.get(str(item.id)) if item is not None else None
            if said and said.get("hours") and not line.labor_hours_per_unit and item.labor_hours_per_unit in (None, 0, float(said["hours"])):
                line.labor_hours_per_unit = float(said["hours"])
                item.labor_hours_per_unit = line.labor_hours_per_unit        # kept on the Pricing Sheet: never asked again
                line.labor_rate_snapshot = line.labor_rate_snapshot or get_labor_rate()
                line.unit_price = (line.material_unit_price if line.material_unit_price is not None else line.unit_price or 0) + line.labor_hours_per_unit * line.labor_rate_snapshot
                if line.material_unit_price is None:
                    line.material_unit_price = line.unit_price - line.labor_hours_per_unit * line.labor_rate_snapshot
                changed.append(line)
    return changed


def labor_filled_payload(quote, lines):
    """What the page needs to show Mike's filled-in times in place: each changed line and each option's new totals."""
    money = lambda v: "${:,.2f}".format(v)  # noqa: E731
    return {"lines": [{"id": l.id, "hours": "%g" % l.labor_hours_per_unit, "total": money(l.total), "labor": "%g" % l.labor_hours,
                       "labor_total": money(l.labor_total), "why": l.mike_labor} for l in lines],
            "options": [{"id": o.id, "total": money(o.total), "client_total": money(o.client_total), "labor_hours": "%g" % o.labor_hours,
                         "labor_total": money(o.labor_total), "pending": bool(o.has_missing_price)} for o in quote.options]}


def zero_labor_items(quote):
    """Pricing Sheet items on this draft with no labor time (0 hr on the sheet and on the line), each once, with Mike's
    suggestion when he has made one: [{item, suggestion}]."""
    if quote.status != "draft":
        return []
    saved = quote.labor_suggestions
    found = {}
    for option in quote.options:
        for line in option.lines:
            item = line.price_item if line.price_item_id else None
            if item is not None and not item.labor_hours_per_unit and not line.labor_hours_per_unit:
                found.setdefault(item.id, {"item": item, "suggestion": saved.get(str(item.id))})
    return sorted(found.values(), key=lambda row: row["item"].name.lower())


MIKE_LABOR_TIMEOUT = 60          # seconds; no retries: Mike is asked only when someone presses Ask Mike, and never ties up the site


def mike_labor_suggestions(items):
    """Mike's labor time for Pricing Sheet items that have none: {price_item_id: {hours, reason}}, from his labor references
    (his time sheet), the labor already on the Pricing Sheet and the Services. Raises when the assistant is not connected."""
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("Mike needs the AI connection (Settings → AI) to suggest times; type a time instead.")
    mike = AiAgent.query.filter(db.func.lower(AiAgent.name) == "mike").first()
    known = [{"name": item.name, "unit": item.unit, "hours_per_unit": item.labor_hours_per_unit}
             for item in PriceItem.query.filter(PriceItem.active.is_(True), PriceItem.labor_hours_per_unit > 0).order_by(PriceItem.name).limit(400).all()]
    asked = [{"price_item_id": item.id, "name": item.name, "unit": item.unit, "category": item.category} for item in items]
    schema = {"type": "object", "properties": {"suggestions": {"type": "array", "items": {"type": "object", "properties": {
        "price_item_id": {"type": "integer"}, "hours_per_unit": {"type": "number", "minimum": 0}, "reason": {"type": "string"}},
        "required": ["price_item_id", "hours_per_unit", "reason"], "additionalProperties": False}}}, "required": ["suggestions"], "additionalProperties": False}
    instructions = f"""You are Mike, Power House Electrical Solutions' labor-estimating specialist.
{build_agent_context(mike)}

Each item below has no labor time yet. Suggest the installed labor hours per the item's own unit (per foot for wire sold by the
foot, per fixture for a light), for one electrician in a typical house. Use your labor references first, then the labor already
on the Pricing Sheet for similar items. reason: one short sentence saying where the time comes from (the reference and line, or
the similar item). These are suggestions the office accepts or edits.

LABOR ALREADY ON THE PRICING SHEET: {json.dumps(known)}"""
    response = OpenAI(max_retries=0).responses.create(model=os.environ.get("OPENAI_MODEL", "gpt-5-mini"), instructions=instructions,
                                                      input=json.dumps(asked), timeout=MIKE_LABOR_TIMEOUT,
                                                      text={"format": {"type": "json_schema", "name": "labor_suggestions", "schema": schema, "strict": True}})
    wanted = {item.id for item in items}
    result = {}
    for row in json.loads(response.output_text).get("suggestions", []):
        hours = row.get("hours_per_unit")
        if row.get("price_item_id") in wanted and isinstance(hours, (int, float)) and 0 <= hours <= 100:
            result[row["price_item_id"]] = {"hours": round(float(hours), 3), "reason": str(row.get("reason") or "").strip()[:300]}
    return result


@app.route("/quotes/<int:quote_id>/labor-suggestions", methods=["POST"])
@login_required
def suggest_quote_labor(quote_id):
    """Parts with no labor time: Mike suggests a time for each (asked once; kept on the quote) and it goes straight onto the
    quote's lines; the page shows it in place."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    rows = zero_labor_items(quote)
    saved = quote.labor_suggestions
    ask = [row["item"] for row in rows if str(row["item"].id) not in saved]
    if not ask and rows:
        changed = apply_labor_suggestions(quote)
        db.session.commit()
        return jsonify({"suggestions": saved, "filled": labor_filled_payload(quote, changed)})
    if ask:
        try:
            for item_id, row in mike_labor_suggestions(ask).items():
                saved[str(item_id)] = row
        except Exception as exc:
            app.logger.exception("Mike labor suggestions failed")
            return jsonify({"error": str(exc) if isinstance(exc, RuntimeError) else f"Mike could not suggest times. {describe_ai_error(exc)}",
                            "suggestions": saved}), 503
        quote.labor_suggest_json = json.dumps(saved)
    changed = apply_labor_suggestions(quote)
    db.session.commit()
    return jsonify({"suggestions": saved, "filled": labor_filled_payload(quote, changed)})


def reprice_service_line(line):
    """A Service line's price from its parts: this quote's own parts when changed (materials, the Service's rentals, and the
    Service's labor plus the labor of what changed), else the Service as it is."""
    service = line.service
    rate = line.labor_rate_snapshot or get_labor_rate()
    if line.parts:
        material = sum((p.quantity or 0) * (p.unit_price or 0) for p in line.parts) + service.rental_total
        if service.use_calculated_labor:
            # 1.83.0: the Calculated time is this quote's own parts × their labor per unit, so a part removed takes its time with it
            labor = sum((p.quantity or 0) * (p.labor_hours or 0) for p in line.parts)
        else:
            labor = max((service.estimated_labor_hours or 0) + sum(((p.quantity or 0) - (p.base_quantity or 0)) * (p.labor_hours or 0) for p in line.parts), 0)
    else:
        material, labor = service.material_total, service.labor_hours
    if line.labor_typed_hours is not None:
        labor = line.labor_typed_hours       # 1.86.0: a labor time typed on this quote's line stays until it is typed again or let go
    line.material_unit_price = round(material, 4)
    line.labor_hours_per_unit = round(labor, 4)
    line.labor_rate_snapshot = rate
    line.unit_price = round(material + labor * rate, 4)


def _num(value, default=None):
    try:
        number = float(str(value).replace("$", "").replace(",", "").strip())
        return number if number >= 0 else default
    except (TypeError, ValueError):
        return default


@app.route("/quotes/options/<int:option_id>/add-service", methods=["POST"])
@login_required
def add_service_to_option(option_id):
    """+ Add a service to one option of a draft quote, how many of it, priced from the Service like any Caden picks."""
    check_csrf()
    option = db.get_or_404(QuoteOption, option_id)
    quote = option.quote
    back = url_for("quote_assistant", job_id=quote.job_id) + f"#option-{option.id}"
    raw = str(request.form.get("service_id", "")).lstrip("s")
    service = db.session.get(Service, int(raw)) if raw.isdigit() else None
    quantity = _num(request.form.get("quantity"), 1) or 1
    if quote.status != "draft":
        flash("Only a draft quote can be changed here.", "error")
        return redirect(back)
    if service is None:
        flash("Pick a service from the list first.", "error")
        return redirect(back)
    if not service_fits(service, quote):
        flash(f"{service.name} is a {service.markets} Service: this is a {market_of(quote)} quote.", "error")
        return redirect(back)
    rate = get_labor_rate()
    line = QuoteOptionService(service=service, service_name=service.name, example_quantity=service.example_quantity, multiplier=round(quantity, 4),
                              unit_price=service.example_total, material_unit_price=service.material_total, labor_hours_per_unit=service.labor_hours,
                              labor_rate_snapshot=rate, manually_edited=True, position=len(option.lines))
    option.lines.append(line)
    db.session.flush()
    quote.messages.append(QuoteMessage(role="assistant", content=f"Added {quantity:g} × {service.name} to {option.tier}."))
    for said in put_options_in_price_order(quote):
        quote.messages.append(QuoteMessage(role="assistant", content=said))
    db.session.commit()
    flash(f"Added {quantity:g} × {service.name} to {option.tier} (now ${option.total:,.2f}).", "success")
    return redirect(back)


@app.route("/quotes/lines/<int:line_id>/quantity", methods=["POST"])
@login_required
def save_line_quantity(line_id):
    """How many of a line on a draft quote (a Panel upgrade x1 -> x2): the line is charged for it, and the options are kept
    in price order."""
    check_csrf()
    line = db.get_or_404(QuoteOptionService, line_id)
    quote = line.option.quote
    back = url_for("quote_assistant", job_id=quote.job_id) + f"#line-{line.id}"
    quantity = _num(request.form.get("quantity"))
    if quote.status != "draft":
        flash("Only a draft quote can be changed here.", "error")
        return redirect(back)
    if not quantity or quantity <= 0 or quantity > 100000:
        flash("Type a quantity above 0 (use Edit this option manually to remove a line).", "error")
        return redirect(back)
    before = line.multiplier or 0
    line.multiplier = round(quantity, 4)
    line.manually_edited = True
    db.session.flush()
    for said in put_options_in_price_order(quote):
        quote.messages.append(QuoteMessage(role="assistant", content=said))
    db.session.commit()
    if request.accept_mimetypes.best == "application/json":
        return jsonify({"ok": True, "quantity": line.multiplier, "total": round(line.total, 2), "option_total": round(line.option.total, 2)})
    flash(f"{line.service_name}: {before:g} → {line.multiplier:g} ({line.option.tier} is now ${line.option.total:,.2f}).", "success")
    return redirect(back)


def same_part(a, b):
    """Two of a Service's part rows are the same part: the same Pricing Sheet item, or the same name."""
    return bool(a["item_id"] and a["item_id"] == b["item_id"]) or canonical_item_name(a["name"]) == canonical_item_name(b["name"])


@app.route("/quotes/lines/<int:line_id>/parts/remove-all", methods=["POST"])
@login_required
def remove_part_everywhere(line_id):
    """1.87.0 (the user, Dec 12, 2026: "remove this item from all options meaning every option that has that service in it gets that item
    removed"): one of a Service's parts comes off this line and off every other option's line of the same Service (or another option of it).
    Only this quote changes; the Service stays as it is. A line left with no parts keeps its last one (remove the line itself instead)."""
    check_csrf()
    line = db.get_or_404(QuoteOptionService, line_id)
    quote = line.option.quote
    back = url_for("quote_assistant", job_id=quote.job_id, open_line=line.id) + f"#svc-line-{line.id}"
    if quote.status != "draft" or not line.service:
        return autosave_reply("Only a Service on a draft quote has parts to change.", back)
    rows, raw = line.part_rows, str(request.form.get("part", ""))
    if not raw.isdigit() or int(raw) >= len(rows):
        return autosave_reply("That part is no longer on this Service: reload the page.", back)
    target = rows[int(raw)]
    changed, kept = [], []
    for option in sorted(quote.options, key=lambda o: o.position):
        for other in list(option.lines):
            if not line.same_service(other):
                continue
            theirs = other.part_rows
            left = [row for row in theirs if not same_part(row, target)]
            if len(left) == len(theirs):
                continue
            if not left:
                kept.append(option.tier)
                continue
            other.parts.clear()
            db.session.flush()
            for position, row in enumerate(left):
                item = db.session.get(PriceItem, row["item_id"]) if row["item_id"] else None
                other.parts.append(QuoteLinePart(price_item=item, name=str(row["name"])[:180], unit=str(row["unit"] or "ea")[:40], quantity=row["qty"] or 0,
                                                 base_quantity=row["base"] or 0, unit_price=row["price"] or 0, labor_hours=row["labor"] or 0, position=position))
            reprice_service_line(other)
            other.manually_edited = True
            if option.tier not in changed:
                changed.append(option.tier)
    if not changed:
        return autosave_reply(f"{target['name']} is the only part left on {line.service_name}" + (f" in {', '.join(kept)}" if kept else "")
                              + ": remove the line itself instead.", back)
    db.session.flush()
    said = f"Removed {target['name']} from {line.service.name} on {', '.join(changed)}." + (
        f" Kept on {', '.join(kept)}, where it is the Service's only part." if kept else "")
    quote.messages.append(QuoteMessage(role="assistant", content=said))
    for note in put_options_in_price_order(quote):
        quote.messages.append(QuoteMessage(role="assistant", content=note))
    db.session.commit()
    return autosave_reply(None, back, said)


@app.route("/quotes/lines/<int:line_id>/parts", methods=["POST"])
@login_required
def save_line_parts(line_id):
    """A Service's parts on this quote line: swapped for other Pricing Sheet items, more or fewer, removed or added. Only
    this quote changes; the Service stays as it is. "Back to the service's parts" undoes it."""
    check_csrf()
    line = db.get_or_404(QuoteOptionService, line_id)
    quote = line.option.quote
    back = url_for("quote_assistant", job_id=quote.job_id, open_line=line.id) + f"#svc-line-{line.id}"
    if quote.status != "draft" or not line.service:
        return autosave_reply("Only a Service on a draft quote has parts to change.", back)
    if request.form.get("reset_labor"):               # 1.86.0: let go of a typed labor time: the Service's time again
        line.labor_typed_hours = None
        reprice_service_line(line)
        db.session.commit()
        return autosave_reply(None, back, f"{line.service_name} uses the Service's labor time again.")
    if request.form.get("reset"):
        line.parts.clear()
        reprice_service_line(line)
        db.session.flush()
        for said in put_options_in_price_order(quote):
            quote.messages.append(QuoteMessage(role="assistant", content=said))
        db.session.commit()
        return autosave_reply(None, back, f"{line.service_name} is back to the Service's own parts.")
    names, items, bases = request.form.getlist("part_name[]"), request.form.getlist("part_item[]"), request.form.getlist("part_base[]")
    qtys, units, prices = request.form.getlist("part_qty[]"), request.form.getlist("part_unit[]"), request.form.getlist("part_price[]")
    removed = set(request.form.getlist("part_remove[]"))
    rows = []

    def take(name, item_id, qty, unit, price, base):
        item = db.session.get(PriceItem, int(item_id)) if str(item_id or "").isdigit() else None
        item = item if item is not None and item.active else None
        name = (item.name if item else str(name or "").strip())[:180]
        if not name or qty is None or qty <= 0:
            return
        rows.append(QuoteLinePart(price_item=item, name=name, unit=(item.unit if item else (str(unit or "").strip() or "ea"))[:40], quantity=qty,
                                  base_quantity=base or 0, unit_price=item.price if item else (_num(price, 0) or 0),
                                  labor_hours=item.labor_hours_per_unit if item else 0, position=len(rows)))
    for i, name in enumerate(names):
        if str(i) in removed:
            continue
        take(name, items[i] if i < len(items) else "", _num(qtys[i] if i < len(qtys) else None), units[i] if i < len(units) else "",
             prices[i] if i < len(prices) else "", _num(bases[i] if i < len(bases) else 0, 0))
    take(request.form.get("new_name"), request.form.get("new_item"), _num(request.form.get("new_qty")), request.form.get("new_unit"), request.form.get("new_price"), 0)
    line.parts.clear()
    db.session.flush()
    for row in rows:
        line.parts.append(row)
    reprice_service_line(line)
    line.manually_edited = True
    db.session.flush()
    for said in put_options_in_price_order(quote):
        quote.messages.append(QuoteMessage(role="assistant", content=said))
    db.session.commit()
    return autosave_reply(None, back, f"Saved {line.service_name}'s parts for this quote: {len(rows)} part(s), ${line.total:,.2f} for this line.")


@app.route("/quotes/<int:quote_id>/type-missing", methods=["POST"])
@login_required
def type_missing_item(quote_id):
    """Needs a price -> "Type it in": a name, a quantity (blank keeps each option's), and a price if you have one. With a
    price it is priced at once (and, ticked, added to the Pricing Sheet for next time); without one the item keeps its new
    name and quantity and still needs a price."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    back = url_for("quote_assistant", job_id=quote.job_id) + "#needs-price"
    if quote.status != "draft":
        flash("Only a draft quote can be priced here.", "error")
        return redirect(back)
    index = request.form.get("typed", "")
    key = request.form.get(f"key_{index}", "").strip()
    lines = [line for option in quote.options for line in option.lines if line.is_missing and
             ((normalize_item_name(line.service_name) or f"line-{line.id}") == key or
              (not key.startswith("line-") and SequenceMatcher(None, normalize_item_name(line.service_name), key).ratio() >= .88))]
    name = request.form.get(f"typed_name_{index}", "").strip()[:180] or (lines[0].service_name if lines else "")
    qty = _num(request.form.get(f"typed_qty_{index}"))
    unit = (request.form.get(f"typed_unit_{index}", "").strip() or "ea")[:40]
    price = _num(request.form.get(f"typed_price_{index}"))
    labor = _num(request.form.get(f"typed_labor_{index}"))          # hours per unit, typed by the office (blank: none yet)
    where = " ".join(request.form.get(f"typed_link_{index}", "").split())[:400]     # a link or a few words: where to get it
    picture = request.form.get(f"typed_image_{index}", "").strip()[:600]             # 1.60.0: the picture of a price found online
    is_link = bool(re.match(r"https?://", where, re.IGNORECASE))
    if not lines or not name:
        flash("That item is no longer waiting for a price.", "error")
        return redirect(back)
    asked = lines[0].service_name
    item = None
    if price is not None and request.form.get(f"typed_save_{index}"):
        lookup = normalize_item_name(name)
        item = PriceItem.query.filter_by(lookup_key=lookup).first()
        if item is None:
            item = PriceItem(name=name, lookup_key=lookup, category="Added on quotes", unit=unit, price=price, labor_hours_per_unit=labor or 0,
                             notes=f"Typed in on the quote for job #{quote.job.job_number}")
            db.session.add(item); db.session.flush()
        if where and is_link:
            item.product_url = where                              # the item's own link from now on
        elif where:
            item.notes = f"Where to get it: {where}"[:255]
        elif labor is not None:
            item.labor_hours_per_unit = labor                     # what the office typed is the item's labor from now on
    rate = quote.labor_rate
    for line in lines:
        if qty:
            line.multiplier = qty
        if item is not None:
            price_line_from_item(line, item)
            if labor is not None:
                line.labor_hours_per_unit = labor; line.labor_rate_snapshot = rate
                line.unit_price = (line.material_unit_price or 0) + labor * rate
        elif price is not None:
            line.service = None; line.price_item = None; line.manual_priced = True; line.service_name = name
            line.example_quantity = f"1 {unit}"; line.material_unit_price = price; line.labor_hours_per_unit = labor or 0
            line.labor_rate_snapshot = rate; line.unit_price = price + (labor or 0) * rate
        else:
            line.service_name = name
        if where and price is not None:
            db.session.flush()                                    # the item's own source first, then what was typed
            set_line_source(line, where, line.material_unit_price if line.material_unit_price is not None else price)
    db.session.flush()
    for said in put_options_in_price_order(quote):
        quote.messages.append(QuoteMessage(role="assistant", content=said))
    if price is None:
        said = f"{asked} is now \"{name}\"{f' × {qty:g}' if qty else ''}: it still needs a price (search for it, or type a price)."
    else:
        said = (f"Typed in: {asked} → {name} at ${price:,.2f}/{unit}" + (" (added to the Pricing Sheet)" if item is not None else " (on this quote only)")
                + (f", quantity {qty:g}" if qty else "") + (f", {labor:g} hr labor each." if labor else ". No labor time yet: type it in the option's lines."))
    quote.messages.append(QuoteMessage(role="assistant", content=said))
    db.session.commit()
    if item is not None and picture and not item.image_path:            # after saving: a picture never holds the database
        got = fetch_public(picture, WEB_PICTURE_MAX + 1)
        if got and got[0] == 200 and not save_price_item_image(item, got[1], "web"):
            db.session.commit()
    flash(said, "success")
    return redirect(back)


@app.route("/quotes/<int:quote_id>/price-order", methods=["POST"])
@login_required
def quote_price_order(quote_id):
    """Put in price order: the draft's options re-ordered so every tier costs more than the one below."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    said = put_options_in_price_order(quote) if quote.status == "draft" else []
    for line in said:
        quote.messages.append(QuoteMessage(role="assistant", content=line))
    db.session.commit()
    flash(said[0] if said else "The options are already in price order.", "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id))


@app.route("/quotes/<int:quote_id>/labor-time", methods=["POST"])
@login_required
def save_item_labor(quote_id):
    """Accept (or edit) a labor time: saved on the Pricing Sheet item, so every later quote has it, and on this draft's lines."""
    check_csrf()
    quote = db.get_or_404(Quote, quote_id)
    item = db.session.get(PriceItem, request.form.get("price_item_id", type=int) or 0)
    hours = request.form.get("hours", type=float)
    if item is None or hours is None or not 0 <= hours <= 100:
        flash("Type the labor hours (0 to 100) for that item.", "error")
        return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#labor-check")
    item.labor_hours_per_unit = round(hours, 4)
    changed = 0
    for option in quote.options:
        for line in option.lines:
            if line.price_item_id == item.id and not line.labor_hours_per_unit:
                line.labor_hours_per_unit = item.labor_hours_per_unit
                line.labor_rate_snapshot = line.labor_rate_snapshot or get_labor_rate()
                line.unit_price = (line.material_unit_price or 0) + line.labor_hours_per_unit * line.labor_rate_snapshot
                changed += 1
    db.session.flush()
    for said in put_options_in_price_order(quote):
        quote.messages.append(QuoteMessage(role="assistant", content=said))
    db.session.commit()
    flash(f"{item.name}: {hours:g} hr per {item.unit} saved on the Pricing Sheet" + (f" and on {changed} line(s) of this quote." if changed else "."), "success")
    return redirect(url_for("quote_assistant", job_id=quote.job_id) + "#labor-check")


def populate_client_from_form(client):
    first_name = request.form.get("first_name", "").strip()
    last_name = request.form.get("last_name", "").strip()
    company_name = request.form.get("company_name", "").strip()
    if not (first_name and last_name) and not company_name:
        return "Enter a first and last name, or a company name."
    client.first_name = first_name or ("" if last_name else company_name)
    client.last_name = last_name
    client.company_name = company_name[:180]
    client.other_contacts = request.form.get("other_contacts", "").strip()
    client.tags = ", ".join(t.strip() for t in request.form.get("tags", "").split(",") if t.strip())[:255]
    client.lead_source = request.form.get("lead_source", "").strip()[:120]
    client.email = request.form.get("email", "").strip()
    client.phone = request.form.get("phone", "").strip()
    client.address_line1 = request.form.get("address_line1", "").strip()
    client.address_line2 = request.form.get("address_line2", "").strip()
    client.city = request.form.get("city", "").strip()
    client.state = request.form.get("state", "").strip() or "PA"
    client.postal_code = request.form.get("postal_code", "").strip()
    client.notes = request.form.get("notes", "").strip()
    return None


def parse_optional_datetime(value, label):
    if not value:
        return None, None
    try:
        return datetime.fromisoformat(value), None
    except ValueError:
        return None, f"{label} must be a valid date and time."


JOB_KINDS = ("residential", "commercial")
app.jinja_env.globals["JOB_KINDS"] = JOB_KINDS


def populate_job_from_form(job):
    client_id = request.form.get("client_id", "")
    client = db.session.get(Client, int(client_id)) if client_id.isdigit() else None
    title = request.form.get("title", "").strip()
    if not client:
        return "Select a client."
    if not title:
        return "Job title is required."
    if request.form.get("kind_sent"):                      # 1.90.0: the form asks Residential or Commercial
        kind = request.form.get("kind", "")
        if kind not in JOB_KINDS:
            return "Pick Residential or Commercial for the job."
        job.kind = kind
    address_line1 = request.form.get("address_line1", "").strip()
    city = request.form.get("city", "").strip()
    state = request.form.get("state", "").strip()
    postal_code = request.form.get("postal_code", "").strip()
    if not address_line1 or not city or not state or not postal_code:
        return "Street address, city, state, and ZIP code are required for automatic travel pricing."
    previous_address = job.job_address
    previous_override = job.drive_minutes_override
    override_value = request.form.get("drive_minutes_override", "").strip()
    try:
        drive_minutes_override = max(float(override_value), 0) if override_value else None
    except ValueError:
        return "Manual one-way travel time must be a number of minutes."
    review_at, error = parse_optional_datetime(request.form.get("review_at", ""), "Site review")
    if error:
        return error
    quote_at, error = parse_optional_datetime(request.form.get("quote_presentation_at", ""), "Quote presentation")
    if error:
        return error
    work_date_value = request.form.get("work_start_date", "")
    work_time_value = request.form.get("work_start_time", "").strip()
    if work_time_value and not re.fullmatch(r"([01]\d|2[0-3]):[0-5]\d", work_time_value):
        return "Work start time must be a time of day."
    job.work_start_time = work_time_value
    try:
        work_start_date = date.fromisoformat(work_date_value) if work_date_value else None
        duration_days = max(int(request.form.get("duration_days", "1") or 1), 1)
    except ValueError:
        return "Work date and duration must be valid."
    status = request.form.get("status", "new_request")
    if status not in JOB_STATUS_LABELS:
        return "Select a valid job status."
    assigned_id = request.form.get("assigned_user_id", "")
    assigned_user = db.session.get(User, int(assigned_id)) if assigned_id.isdigit() else None
    job.client = client
    job.title = title
    job.description = request.form.get("description", "").strip()
    job.address_line1 = address_line1
    job.address_line2 = request.form.get("address_line2", "").strip()
    job.city = city
    job.state = state
    job.postal_code = postal_code
    job.drive_minutes_override = drive_minutes_override
    if (previous_address and previous_address != job.job_address) or previous_override != drive_minutes_override:
        job.drive_minutes = None; job.drive_distance_miles = None; job.drive_checked_at = None; job.drive_error = ""
    job.status = status
    job.assigned_user = assigned_user
    job.review_at = review_at
    job.quote_presentation_at = quote_at
    job.work_start_date = work_start_date
    job.duration_days = duration_days
    job.internal_notes = request.form.get("internal_notes", "").strip()
    try:
        job.contract_amount = max(float(request.form.get("contract_amount", job.contract_amount or 0) or 0), 0)
        job.material_cost = max(float(request.form.get("material_cost", job.material_cost or 0) or 0), 0)
    except ValueError:
        return "Job value and material cost must be valid numbers."
    return None


def save_price_item_from_form(item=None):
    name = request.form.get("name", "").strip()
    if not name:
        return "Item name is required.", item
    lookup_key = normalize_item_name(name)
    supplier_names = request.form.getlist("supplier_name[]")
    supplier_numbers = request.form.getlist("supplier_part_number[]")
    supplier_parts = []
    seen_supplier_parts = set()
    for index, raw_number in enumerate(supplier_numbers):
        number = raw_number.strip()
        if not number:
            continue
        supplier = (supplier_names[index].strip() if index < len(supplier_names) else "") or "Other"
        key = (canonical_item_name(supplier), canonical_part_number(number))
        if key in seen_supplier_parts:
            continue
        seen_supplier_parts.add(key); supplier_parts.append((supplier, number))
    legacy_cooper = request.form.get("cooper_part_number", "").strip()
    if legacy_cooper and not any("cooper" in canonical_item_name(supplier) for supplier, _ in supplier_parts):
        supplier_parts.append(("Cooper Electric", legacy_cooper))
    part_number = next((number for supplier, number in supplier_parts if "cooper" in canonical_item_name(supplier)), "")
    # Renaming an existing row must only be blocked by a different active row.
    # Hidden/deleted historical rows are intentionally ignored during edits.
    duplicate = find_duplicate_price_item(
        name,
        part_number,
        exclude_id=item.id if item else None,
        include_inactive=item is None,
        supplier_parts=supplier_parts,
    )
    if duplicate and item is not None:
        return f'"{name}" matches existing item "{duplicate.name}". Edit that item instead.', item
    if duplicate and item is None and duplicate.active:
        return f'"{name}" already exists as "{duplicate.name}". The existing item was kept.', duplicate
    try:
        price = max(float(request.form.get("price", "0") or 0), 0)
        labor_hours = max(float(request.form.get("labor_hours_per_unit", "0") or 0), 0)
    except ValueError:
        return "Price and labor hours must be numbers.", item
    if item is not None:
        # Older cleanup operations can leave an inactive row holding the unique
        # lookup key for a name. Archive that hidden key so the visible row can
        # be renamed without resurrecting or overwriting historical data.
        archived_hidden_key = False
        for hidden in PriceItem.query.filter(PriceItem.id != item.id, PriceItem.lookup_key == lookup_key, PriceItem.active.is_(False)).all():
            hidden.lookup_key = f"archived-{hidden.id}-{lookup_key}"
            archived_hidden_key = True
        if archived_hidden_key:
            db.session.flush()
    item = item or duplicate or PriceItem()
    item.name = name
    item.lookup_key = lookup_key
    item.category = request.form.get("category", "").strip() or "General"
    item.unit = request.form.get("unit", "").strip() or "ea"
    item.price = price
    item.labor_hours_per_unit = labor_hours
    item.cooper_part_number = part_number
    item.notes = request.form.get("notes", "").strip()
    if "lumens" in request.form:
        try:
            typed = float(request.form.get("lumens", "").replace(",", "").strip() or 0)
            if (typed or None) != item.lumens:
                item.lumens = typed if typed > 0 else None
                item.lumens_source = "typed" if typed > 0 else ""
        except ValueError:
            return "Lumens must be a number.", item
    item.active = True
    # Reconcile supplier rows in place. Clearing and recreating an unchanged
    # part number can make SQLite insert the replacement before deleting the
    # original, which violates the supplier-part unique constraint.
    existing_rows = list(item.supplier_parts)
    unmatched_rows = list(existing_rows)
    unmatched_parts = []
    for supplier, number in supplier_parts:
        exact = next((row for row in unmatched_rows if canonical_item_name(row.supplier) == canonical_item_name(supplier) and canonical_part_number(row.part_number) == canonical_part_number(number)), None)
        if exact:
            exact.supplier = supplier
            exact.part_number = number
            unmatched_rows.remove(exact)
        else:
            unmatched_parts.append((supplier, number))
    # Reuse old rows for changed values before creating any new rows.
    for supplier, number in unmatched_parts:
        if unmatched_rows:
            row = unmatched_rows.pop(0)
            row.supplier = supplier
            row.part_number = number
        else:
            item.supplier_parts.append(SupplierPartNumber(supplier=supplier, part_number=number))
    for row in unmatched_rows:
        item.supplier_parts.remove(row)
    db.session.add(item)
    db.session.commit()
    return None, item


STEP_PICTURES = {".png", ".jpg", ".jpeg", ".webp", ".gif"}
STEP_LIMIT = 60


def save_service_steps(service):
    """The step builder: rows in the order they are on the page (step_key[] names each row's picture box). A row with no
    title, words or picture is left out; a step removed on the page is removed; pictures are never deleted from disk.
    Steps are kept when the switch is turned off (they just aren't shown), so turning it back on brings them back."""
    service.has_steps = request.form.get("has_steps") == "on"
    keys = request.form.getlist("step_key[]")
    if not keys and "steps_sent" not in request.form:
        return None                                    # a form without the builder (an older page) leaves the steps alone
    ids, titles, bodies = request.form.getlist("step_id[]"), request.form.getlist("step_title[]"), request.form.getlist("step_body[]")
    existing = {str(step.id): step for step in service.steps}
    upload_dir = os.path.join(app.static_folder, "uploads", "services")
    kept = []
    for index, key in enumerate(keys[:STEP_LIMIT]):
        key = re.sub(r"[^0-9a-z_-]", "", key.lower())[:40]
        step = existing.get(ids[index] if index < len(ids) else "") or ServiceStep()
        title = (titles[index] if index < len(titles) else "").strip()[:200]
        body = (bodies[index] if index < len(bodies) else "").strip()[:8000]
        picture = request.files.get(f"step_image_{key}")
        if request.form.get(f"step_image_remove_{key}") == "on":
            step.image_filename = None
        if picture and picture.filename:
            extension = os.path.splitext(picture.filename)[1].lower()
            if extension not in STEP_PICTURES:
                return f"Step {len(kept) + 1}: the picture must be a PNG, JPG, WEBP or GIF (not {picture.filename})."
            os.makedirs(upload_dir, exist_ok=True)
            stored = f"{secrets.token_hex(8)}-step-{secure_filename(picture.filename) or 'picture' + extension}"
            picture.save(os.path.join(upload_dir, stored))
            step.image_filename = stored
        if not (title or body or step.image_filename):
            continue
        step.title, step.body, step.position = title, body, len(kept)
        kept.append(step)
    service.steps[:] = kept
    if service.has_steps and not kept:
        return "Add at least one step, or turn off step-by-step instructions."
    return None


INFO_LINES_MAX = 40        # 1.61.0: a Service's information lines (no cost)


def flash_sheet_additions():
    """1.81.0: tell the office which of a Service's parts were added to the Pricing Sheet (or confirmed there)."""
    added, confirmed = getattr(g, "service_sheet_added", []), getattr(g, "service_sheet_confirmed", [])
    if added:
        flash("Added to the Pricing Sheet: " + "; ".join(added) + ".", "success")
    if confirmed:
        flash("Confirmed on the Pricing Sheet (from Cooper's catalog): " + "; ".join(confirmed) + ".", "success")


def populate_service_from_form(service):
    name = request.form.get("name", "").strip()
    if not name:
        return "Service name is required."
    # names only: loading every Service (and, through its relationships, every part) took most of a save's time
    duplicate_name = next((other for other_id, other in db.session.query(Service.id, Service.name)
                           if other_id != service.id and canonical_item_name(other) == canonical_item_name(name)), None)
    if duplicate_name:
        return f'A service named "{duplicate_name}" already exists. Edit or reuse that service instead.'
    service.name = name
    service.category = request.form.get("category", "").strip() or "General"
    service.description = request.form.get("description", "").strip()
    service.example_quantity = request.form.get("example_quantity", "").strip() or "1 job"
    try:
        service.estimated_labor_hours = max(float(request.form.get("estimated_labor_hours", "0") or 0), 0)
    except ValueError:
        return "The proposed time must be a number of hours."
    if request.form.get("labor_sent"):                 # 1.83.0: the switch is saved only by a form that shows it
        service.use_calculated_labor = request.form.get("use_calculated_labor") == "1"

    drawing = request.files.get("drawing")
    if drawing and drawing.filename:
        extension = os.path.splitext(drawing.filename)[1].lower()
        if extension not in {".png", ".jpg", ".jpeg", ".webp", ".gif", ".pdf"}:
            return "Drawing must be a PNG, JPG, WEBP, GIF, or PDF."
        upload_dir = os.path.join(app.static_folder, "uploads", "services")
        os.makedirs(upload_dir, exist_ok=True)
        safe_name = secure_filename(drawing.filename)
        unique_name = f"{secrets.token_hex(8)}-{safe_name}"
        drawing.save(os.path.join(upload_dir, unique_name))
        service.drawing_filename = unique_name

    if request.form.get("markets_sent"):                # 1.65.0: Residential, Commercial or both (the toggles at the top)
        picked = [m for m in ("residential", "commercial") if request.form.get(f"market_{m}")]
        if not picked:
            return "Pick Residential, Commercial or both: which quotes may use this service."
        service.markets = picked[0] if len(picked) == 1 else "both"
    if request.form.get("option_sent") and service.option_group_id:     # 1.74.0: this option's name and sort order
        label = " ".join(request.form.get("option_name", "").split())[:OPTION_NAME_MAX]
        try:
            sort = int(request.form.get("option_sort", "") or 10)
        except ValueError:
            return "The option's sort order must be a whole number (10, 20, 30 …)."
        if sort < 0 or sort > OPTION_SORT_MAX:
            return f"The option's sort order must be between 0 and {OPTION_SORT_MAX}."
        if label and any(s.id != service.id and option_label(s).casefold() == label.casefold() for s in service_options(service)):
            return f'Another option of this service is already called "{label}".'
        service.option_name, service.option_sort = label, sort
    if request.form.get("info_sent"):
        service.info_json = json.dumps([t.strip()[:300] for t in request.form.getlist("info_line[]") if t.strip()][:INFO_LINES_MAX])
    if request.form.get("client_sent"):
        service.client_lines_json = json.dumps([" ".join(t.split())[:300] for t in request.form.getlist("client_line[]") if t.strip()][:INFO_LINES_MAX])
    error = save_service_steps(service)
    if error:
        return error

    item_names = request.form.getlist("item_name[]")
    quantities = request.form.getlist("item_quantity[]")
    units = request.form.getlist("item_unit[]")
    prices = request.form.getlist("item_price[]")
    cooper_part_numbers = request.form.getlist("item_cooper_part_number[]")
    notes = request.form.getlist("item_notes[]")
    price_item_ids = request.form.getlist("item_price_id[]")
    labors = request.form.getlist("item_labor[]")      # 1.83.0: each part's labor time, kept on its Pricing Sheet item
    if len(labors) != len(item_names):
        labors = []                                    # a form without the boxes (or a mismatched one) changes no labor time
    for position, typed in enumerate(labors):          # checked before anything on the Service changes
        if typed.strip() and _num(typed) is None:
            return f'The labor time for "{item_names[position].strip() or "a part"}" must be a number of hours.'
    service.items.clear()
    service_lines_by_price_item = {}
    added_to_sheet, confirmed_on_sheet = [], []
    g.service_sheet_added, g.service_sheet_confirmed = added_to_sheet, confirmed_on_sheet
    for position, item_name in enumerate(item_names):
        item_name = item_name.strip()
        if not item_name:
            continue
        try:
            quantity = max(float(quantities[position] or 0), 0)
            price = max(float(prices[position] or 0), 0)
        except (ValueError, IndexError):
            return f'Quantity and price for "{item_name}" must be numbers.'
        unit = (units[position].strip() if position < len(units) else "ea") or "ea"
        cooper_part_number = cooper_part_numbers[position].strip() if position < len(cooper_part_numbers) else ""
        price_item = None
        renamed_from = None
        if position < len(price_item_ids) and price_item_ids[position].isdigit():
            price_item = db.session.get(PriceItem, int(price_item_ids[position]))
            if price_item and not price_item.active:
                price_item = None
            elif price_item and canonical_item_name(price_item.name) != canonical_item_name(item_name):
                # The user renamed the Service row instead of selecting the
                # existing catalog suggestion, so this is a new catalog item.
                renamed_from, price_item = price_item, None
        if price_item is None:
            price_item = find_duplicate_price_item(item_name, cooper_part_number, include_inactive=True, supplier_parts=[("Cooper Electric", cooper_part_number)] if cooper_part_number else [])
        if price_item is None:
            # 1.81.0 (the user, Dec 11, 2026: "when adding items in a service on the services page, if they dont exist in the pricing sheet they
            # should be added, that is like the only spot where a manual enry can just be added straight to the pricing sheet"): a part typed here
            # that isn't on the sheet is added to it with the price typed. A renamed row whose price box still shows the old item's price
            # never passes that price on (it is left at $0 and the office is told).
            stale = renamed_from is not None and abs((renamed_from.price or 0) - price) < 0.005 and price > 0
            price_item = PriceItem(name=item_name, lookup_key=normalize_item_name(item_name), category="General", unit=unit, price=0 if stale else price,
                                   cooper_part_number=cooper_part_number, notes=f"Added from the Service {service.name or 'form'}"[:255])
            if cooper_part_number:
                price_item.supplier_parts.append(SupplierPartNumber(supplier="Cooper Electric", part_number=cooper_part_number))
            db.session.add(price_item)
            added_to_sheet.append(item_name + (" (no price yet: type it on the Pricing Sheet)" if stale or not price else f" at ${price:,.2f}"))
        else:
            if price_item.category == UNCONFIRMED and confirm_sheet_item(price_item, "from a Service"):
                confirmed_on_sheet.append(price_item.name)     # one of Cooper's catalog items, now a normal Pricing Sheet item
            price_item.active = True
            price_item.price = price
            price_item.unit = unit
            price_item.cooper_part_number = cooper_part_number
            cooper_rows = [row for row in price_item.supplier_parts if "cooper" in canonical_item_name(row.supplier)]
            if cooper_part_number and cooper_rows:
                # Update the existing row in place. Deleting and recreating an
                # identical row can violate SQLite's unique constraint because
                # inserts may be flushed before pending deletes.
                keeper = next((row for row in cooper_rows if canonical_part_number(row.part_number) == canonical_part_number(cooper_part_number)), cooper_rows[0])
                keeper.supplier = "Cooper Electric"
                keeper.part_number = cooper_part_number
                for extra in cooper_rows:
                    if extra is not keeper:
                        price_item.supplier_parts.remove(extra)
            elif cooper_part_number:
                price_item.supplier_parts.append(SupplierPartNumber(supplier="Cooper Electric", part_number=cooper_part_number))
            else:
                for row in cooper_rows:
                    price_item.supplier_parts.remove(row)
        typed_labor = labors[position].strip() if labors else ""
        if typed_labor:
            price_item.labor_hours_per_unit = _num(typed_labor, 0)
        db.session.flush()
        if price_item.id in service_lines_by_price_item:
            existing_line = service_lines_by_price_item[price_item.id]
            existing_line.quantity += quantity
            extra_note = notes[position].strip() if position < len(notes) else ""
            if extra_note and extra_note not in existing_line.notes:
                existing_line.notes = "; ".join(filter(None, [existing_line.notes, extra_note]))
            continue
        line = ServiceItem(name=price_item.name, quantity=quantity, unit=price_item.unit, unit_price=price_item.price, notes=notes[position].strip() if position < len(notes) else "", position=position)
        line.pricing_link = ServiceItemPricingLink(price_item=price_item)
        service.items.append(line)
        db.session.add(line)
        service_lines_by_price_item[price_item.id] = line

    service.tools.clear()
    tool_names = request.form.getlist("tool_name[]")
    tool_ids = request.form.getlist("tool_id[]")
    tool_notes = request.form.getlist("tool_notes[]")
    critical_tools = set(request.form.getlist("tool_critical[]"))
    for position, tool_name in enumerate(tool_names):
        tool_name = tool_name.strip()
        if tool_name:
            catalog_tool = None
            if position < len(tool_ids) and tool_ids[position].isdigit():
                catalog_tool = db.session.get(ToolCatalog, int(tool_ids[position]))
                if catalog_tool and not catalog_tool.active:
                    catalog_tool = None
                elif catalog_tool and normalize_item_name(catalog_tool.name) != normalize_item_name(tool_name):
                    catalog_tool = None
            if catalog_tool is None:
                catalog_tool = ToolCatalog.query.filter_by(lookup_key=normalize_item_name(tool_name), active=True).first()
            if catalog_tool is None:
                catalog_tool = ToolCatalog(name=tool_name, lookup_key=normalize_item_name(tool_name), tool_type="Other", rental_cost=0)
                db.session.add(catalog_tool)
                db.session.flush()
            service.tools.append(ServiceTool(tool_id=catalog_tool.id, name=catalog_tool.name, tool_type=catalog_tool.tool_type, rental_cost=catalog_tool.rental_cost, notes=tool_notes[position].strip() if position < len(tool_notes) else "", is_critical=str(position) in critical_tools, position=position))
    return None


# ---------------- The Pipeline (1.68.0) ----------------
# The user's pipeline (Dec 10, 2026): new request -> assessment scheduled -> assessment done, needs a quote -> quote ready
# with the day to go back -> presented, waiting on the client -> quote approved. One column per stage, every open job a card;
# dragging a card to another column changes the job itself (`pipeline_move`). The old flow chart (FlowChart) is gone from the
# site; its table and saved data stay. /flow sends old bookmarks here.

PIPELINE_STAGES = [
    ("new_request", "New request", "Just came in", None),
    ("review_scheduled", "Assessment scheduled", "The site visit is booked", "review_at"),
    ("working_quote", "Assessment done — needs a quote", "The electrician sets the day to go back", "quote_presentation_at"),
    ("quote_scheduled", "Quote ready — return day set", "Quote built, the visit to present it is booked", "quote_presentation_at"),
    ("awaiting_decision", "Presented — waiting on client", "Quote shown, waiting for a yes", None),
    ("approved", "Quote approved", "They said yes: payment terms and materials next", None),
]
PIPELINE_STATUSES = [key for key, *_ in PIPELINE_STAGES]
PIPELINE_DATE_FIELD = {key: field for key, _l, _h, field in PIPELINE_STAGES}
PIPELINE_APPROVED_DAYS = 30            # approved jobs leave the board 30 days after they last changed
PIPELINE_MAX = 800


def pipeline_card(job):
    when, said = None, ""
    if job.status == "review_scheduled" and job.review_at:
        when, said = job.review_at, "Assessment"
    elif job.status in ("working_quote", "quote_scheduled") and job.quote_presentation_at:
        when, said = job.quote_presentation_at, "Back with the quote"
    elif job.status == "awaiting_decision" and job.quote_presentation_at:
        when, said = job.quote_presentation_at, "Presented"
    local_when = when                   # review_at / quote_presentation_at are kept as typed (Pennsylvania's clock), like the job form
    return {"id": job.id, "number": job.job_number, "title": job.title, "status": job.status,
            "client": job.client.full_name if job.client else "No client", "url": url_for("job_detail", job_id=job.id),
            "when": local_when.isoformat(timespec="minutes") if local_when else "", "when_said": said,
            "when_text": local_when.strftime("%b %-d, %-I:%M %p") if local_when else "",
            "who": job.assigned_user.username if job.assigned_user else ""}


def pipeline_data():
    """Every open job from a new request to an approved quote: one read, the client by a join, nothing else loaded."""
    since = datetime.utcnow() - timedelta(days=PIPELINE_APPROVED_DAYS)
    jobs = (Job.query.join(Client, Job.client_id == Client.id, isouter=True)
            .options(db.contains_eager(Job.client).lazyload(Client.jobs), db.defer(Job.jobber_raw), db.joinedload(Job.assigned_user),
                     db.lazyload(Job.schedule_visits), db.lazyload(Job.visits), db.lazyload(Job.expenses))
            .filter(Job.status.in_(PIPELINE_STATUSES), Job.archived_at.is_(None))
            .filter(db.or_(Job.status != "approved", Job.updated_at >= since))
            .order_by(Job.updated_at.desc()).limit(PIPELINE_MAX).all())
    cards = [pipeline_card(job) for job in jobs]
    counts = materials_counts([c["id"] for c in cards if c["status"] == "approved"])
    for card in cards:
        if card["status"] == "approved":
            state = materials_words(counts.get(card["id"]))
            card["materials"], card["materials_ready"] = state["words"], state["ready"]
    return {"stages": [{"key": key, "label": label, "hint": hint, "date": bool(field),
                        "count": sum(1 for c in cards if c["status"] == key)} for key, label, hint, field in PIPELINE_STAGES],
            "jobs": cards, "at": datetime.utcnow().isoformat(timespec="seconds")}


@app.route("/flow")
@login_required
def flow_page():
    return redirect(url_for("pipeline_page"))


@app.route("/pipeline")
@login_required
def pipeline_page():
    return render_template("pipeline.html", pipeline=pipeline_data(), stages=PIPELINE_STAGES)


@app.route("/pipeline/jobs.json")
@login_required
def pipeline_jobs():
    return jsonify(pipeline_data())


@app.route("/pipeline/move", methods=["POST"])
@login_required
def pipeline_move():
    """A card dropped in another column: the job's status becomes that stage's (and its day, when one was picked)."""
    token = session.get("csrf_token")
    sent = request.headers.get("X-CSRF-Token", "") or request.form.get("csrf_token", "")
    if not token or not sent or not secrets.compare_digest(token, sent):
        return jsonify({"ok": False, "said": "Your session expired. Reload the page."}), 400
    body = request.get_json(silent=True) or request.form
    job = db.session.get(Job, int(body.get("job_id") or 0)) if str(body.get("job_id") or "").isdigit() else None
    status = str(body.get("status") or "")
    if job is None:
        return jsonify({"ok": False, "said": "That job is gone. Reload the page."}), 404
    if status not in PIPELINE_STATUSES:
        return jsonify({"ok": False, "said": "That is not a pipeline stage."}), 400
    if job.archived_at is not None or job.status not in PIPELINE_STATUSES:
        return jsonify({"ok": False, "said": "Job #%s is %s now, so it is no longer on the pipeline. Reload the page." % (job.job_number, job.status_label.lower())}), 409
    when_text = str(body.get("when") or "").strip()
    when = None
    if when_text:
        try:
            when = datetime.fromisoformat(when_text)
        except ValueError:
            return jsonify({"ok": False, "said": "That date and time could not be read."}), 400
    field = PIPELINE_DATE_FIELD.get(status)
    if when and field:
        setattr(job, field, when)
    job.status = status
    job.updated_at = datetime.utcnow()
    db.session.commit()
    return jsonify({"ok": True, "job": pipeline_card(job), "said": "Job #%s is now %s." % (job.job_number, dict((k, l) for k, l, *_ in PIPELINE_STAGES)[status])})


# ---------------- Jobber (Settings -> Jobber) ----------------
# "Pull from Jobber" reads clients, requests, quotes and jobs out of Jobber (read only, jobber.py) into a
# file under instance/jobber/, and shows what an import would do. "Import" backs up the database and then
# creates or updates clients and jobs here. Records are linked by their Jobber id, so pulling again never
# duplicates anything; a record edited here since the last pull only gets its blank fields filled.

import jobber as jb

JOBBER_DIR = os.path.join(basedir, "instance", "jobber")


def jobber_setting(key, default=""):
    row = db.session.get(CompanySetting, "jobber_" + key)
    return row.value if row and row.value is not None else default


def put_jobber_setting(key, value, commit=True):
    row = db.session.get(CompanySetting, "jobber_" + key) or CompanySetting(key="jobber_" + key)
    row.value = value if isinstance(value, str) else json.dumps(value, default=str)
    db.session.add(row)
    if commit:
        db.session.commit()


def jobber_secret(key):
    stored = jobber_setting(key)
    if not stored:
        return ""
    try:
        return supplier_cipher().decrypt(stored.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def put_jobber_secret(key, value, commit=True):
    put_jobber_setting(key, supplier_cipher().encrypt(value.encode("utf-8")).decode("ascii") if value else "", commit)


def jobber_json(key):
    try:
        value = json.loads(jobber_setting(key) or "{}")
        return value if isinstance(value, dict) else {}
    except ValueError:
        return {}


def jobber_session():
    tokens = {}
    try:
        tokens = json.loads(jobber_secret("tokens") or "{}")
    except ValueError:
        pass
    return jb.Session(jobber_setting("client_id"), jobber_secret("client_secret"), tokens,
                      save=lambda fresh: put_jobber_secret("tokens", json.dumps(fresh)))


def jobber_connected():
    return bool(jobber_setting("client_id") and jobber_secret("tokens"))


def jobber_callback_url():
    return url_for("jobber_callback", _external=True, _scheme="https")


def jobber_pull_state():
    state = jobber_json("pull")
    if state.get("status") == "running":
        try:
            started = datetime.fromisoformat(state.get("started_at", ""))
        except ValueError:
            started = None
        if started is None or datetime.utcnow() - started > timedelta(minutes=30):
            state.update(status="failed", error="The pull stopped without finishing (the web worker restarted). Pull again.")
            put_jobber_setting("pull", state)
    return state


def jobber_pulled():
    """The newest pull's data, or None."""
    path = jobber_pull_state().get("file") or ""
    if not path or not os.path.isfile(path):
        return None
    try:
        with open(path, encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _jobber_pull_worker(by, update=False):
    with app.app_context():
        state = {"status": "running", "started_at": datetime.utcnow().isoformat(timespec="seconds"), "by": by, "log": [], "update": update}

        def say(line):
            state["log"] = (state["log"] + [line])[-12:]
            put_jobber_setting("pull", state)

        try:
            data = jb.pull(jobber_session(), say)
            os.makedirs(JOBBER_DIR, exist_ok=True)
            path = os.path.join(JOBBER_DIR, "pull-%s.json" % datetime.utcnow().strftime("%Y%m%d-%H%M%S"))
            with open(path, "w", encoding="utf-8") as handle:
                json.dump(data, handle)
            rel.prune(JOBBER_DIR, "pull-*.json", 5)
            state.update(status="done", file=path, finished_at=datetime.utcnow().isoformat(timespec="seconds"),
                         counts={k: len(data.get(k) or []) for k in jb.ORDER}, account=(data.get("account") or {}).get("name", ""),
                         calls=data.get("calls", 0))
            say("Done: %s." % ", ".join("%d %s" % (len(data.get(k) or []), k) for k in jb.ORDER))
            if update:                                     # Update from Jobber: bring everything new over now
                state["status"] = "running"; say("Bringing over what's new…")
                summary = jobber_update_all(data, by)
                state.update(status="done", updated=summary)
                say("Updated: %d new clients, %d new jobs, %d visits, %d time entries, %d expenses." % (
                    summary["clients_new"], summary["jobs_new"], summary["visits"], summary["time"], summary["expenses"]))
        except jb.JobberError as exc:
            db.session.rollback()
            state.update(status="failed", error=str(exc), finished_at=datetime.utcnow().isoformat(timespec="seconds"))
            put_jobber_setting("pull", state)
        except Exception as exc:  # noqa: BLE001 — a pull never takes the web worker down
            db.session.rollback()
            state.update(status="failed", error="Unexpected %s: %s" % (exc.__class__.__name__, exc),
                         finished_at=datetime.utcnow().isoformat(timespec="seconds"))
            put_jobber_setting("pull", state)


def _digits(text):
    return re.sub(r"\D", "", text or "")[-10:]


def _edited_here(row):
    """True when someone changed this record here after the last pull: then the pull only fills blanks."""
    return bool(row.jobber_synced_at and row.updated_at and row.updated_at > row.jobber_synced_at)


def jobber_plan(data):
    """What an import of `data` would do, without changing anything.
    Returns {"clients": [...], "jobs": [...], "counts": {...}}; each entry says new · link · update · fill."""
    linked = {c.jobber_id: c for c in Client.query.filter(Client.jobber_id != "").all()}
    unlinked = Client.query.filter(Client.jobber_id == "").all()
    by_email = {c.email.strip().lower(): c for c in unlinked if c.email.strip()}
    by_phone = {_digits(c.phone): c for c in unlinked if len(_digits(c.phone)) >= 7}
    by_name = {(c.first_name.strip().lower(), c.last_name.strip().lower()): c for c in unlinked}
    taken = set()
    clients = []
    for raw in data.get("clients") or []:
        fields = jb.client_fields(raw)
        row, how = linked.get(fields["jobber_id"]), ""
        if row is None:
            for key, table, label in ((fields["email"].lower(), by_email, "same email"), (_digits(fields["phone"]), by_phone, "same phone"),
                                      ((fields["first_name"].lower(), fields["last_name"].lower()), by_name, "same name")):
                candidate = table.get(key) if key and key != ("", "") else None
                if candidate is not None and candidate.id not in taken and (not isinstance(key, str) or len(key) >= 3):
                    row, how = candidate, label
                    break
        if row is not None:
            taken.add(row.id)
        action = "new" if row is None else ("link" if not row.jobber_id else ("fill" if _edited_here(row) else "update"))
        clients.append({"fields": fields, "raw": raw, "client": row, "action": action, "why": how})

    local_jobs = Job.query.filter(db.or_(Job.jobber_id != "", Job.jobber_quote_id != "", Job.jobber_request_id != "")).all()
    by_job = {j.jobber_id: j for j in local_jobs if j.jobber_id}
    by_quote = {j.jobber_quote_id: j for j in local_jobs if j.jobber_quote_id}
    by_request = {j.jobber_request_id: j for j in local_jobs if j.jobber_request_id}
    quotes = {q.get("id"): q for q in (data.get("quotes") or [])}
    requests_ = {r.get("id"): r for r in (data.get("requests") or [])}
    jobs_raw = data.get("jobs") or []
    quotes_with_jobs = {(j.get("quote") or {}).get("id") for j in jobs_raw}
    requests_onward = {(q.get("request") or {}).get("id") for q in quotes.values()} | {(j.get("request") or {}).get("id") for j in jobs_raw}
    entries = []
    for raw in data.get("requests") or []:
        fields = jb.request_fields(raw)
        if fields["skip"] or fields["jobber_id"] in requests_onward:
            continue
        entries.append(("request", fields, {"request": raw}, by_request.get(fields["jobber_id"])))
    for raw in data.get("quotes") or []:
        fields = jb.quote_fields(raw)
        if fields["jobber_id"] in quotes_with_jobs or fields["quote_status"] == "converted":
            continue
        row = by_quote.get(fields["jobber_id"]) or by_request.get(fields["request_jobber_id"] or "-")
        entries.append(("quote", fields, {"quote": raw, "request": requests_.get(fields["request_jobber_id"])}, row))
    for raw in jobs_raw:
        fields = jb.job_fields(raw)
        row = by_job.get(fields["jobber_id"]) or by_quote.get(fields["quote_jobber_id"] or "-") or by_request.get(fields["request_jobber_id"] or "-")
        entries.append(("job", fields, {"job": raw, "quote": quotes.get(fields["quote_jobber_id"]), "request": requests_.get(fields["request_jobber_id"])}, row))
    jobs = []
    for kind, fields, raw, row in entries:
        action = "new" if row is None else ("fill" if _edited_here(row) else "update")
        jobs.append({"kind": kind, "fields": fields, "raw": raw, "job": row, "action": action})
    counts = {"clients_" + a: sum(1 for c in clients if c["action"] == a) for a in ("new", "link", "update", "fill")}
    counts.update({"jobs_" + a: sum(1 for j in jobs if j["action"] == a) for a in ("new", "update", "fill")})
    counts.update({"from_" + k: sum(1 for j in jobs if j["kind"] == k) for k in ("request", "quote", "job")})
    return {"clients": clients, "jobs": jobs, "counts": counts}


CLIENT_FIELDS = ("first_name", "last_name", "company_name", "email", "phone", "address_line1", "address_line2", "city", "state",
                 "postal_code", "other_contacts", "tags", "lead_source")


def _put(row, field, value, fill_only):
    if value is None or value == "":
        return
    if fill_only and getattr(row, field) not in (None, "", 0, 0.0):
        return
    setattr(row, field, value)


def jobber_apply(data):
    """Import `data`: create or update clients and jobs. Returns the plan's counts."""
    plan = jobber_plan(data)
    now = datetime.utcnow()
    client_for = {}
    for entry in plan["clients"]:
        fields, row = entry["fields"], entry["client"]
        fill_only = entry["action"] in ("fill", "link")       # a client matched here keeps what it has; blanks are filled
        if row is None:
            row = Client(first_name=fields["first_name"], last_name=fields["last_name"], state=fields["state"] or "PA",
                         created_at=fields["created_at"] or now)
            db.session.add(row)
            fill_only = False
        for field in CLIENT_FIELDS:
            _put(row, field, fields[field], fill_only)
        row.jobber_id, row.jobber_url = fields["jobber_id"], fields["jobber_url"] or row.jobber_url
        row.jobber_raw = json.dumps(entry["raw"])
        known = {p.jobber_id for p in row.properties if p.jobber_id}
        for prop in fields["properties"]:
            same_as_primary = (prop["address_line1"] or "").lower() == (row.address_line1 or "").lower()
            if prop["jobber_id"] in known or same_as_primary or not prop["address_line1"]:
                continue
            row.properties.append(ClientProperty(**prop))
        row.jobber_synced_at = now
        client_for[fields["jobber_id"]] = row
    db.session.flush()

    touched = []
    for entry in plan["jobs"]:
        fields, row = entry["fields"], entry["job"]
        client = client_for.get(fields.get("client_jobber_id"))
        if client is None and row is None:
            continue                                   # a record whose client did not come over: skipped
        fill_only = entry["action"] == "fill"
        if row is None:
            row = Job(client=client, title=fields["title"], job_number=next_job_number(), source="jobber",
                      created_at=fields.get("created_at") or now, state="")
            db.session.add(row)
            fill_only = False
        for field in ("title", "description", "address_line1", "address_line2", "city", "state", "postal_code"):
            _put(row, field, fields.get(field), fill_only)
        if not row.address_line1 and client is not None:
            for field in ("address_line1", "address_line2", "city", "state", "postal_code"):
                setattr(row, field, getattr(client, field) or getattr(row, field))
        if not fill_only:
            row.status = fields["status"]
            if entry["kind"] == "job":
                row.work_start_date = fields["work_start_date"] or row.work_start_date
                row.duration_days = fields["duration_days"] or row.duration_days
            if entry["kind"] == "request" and fields.get("review_at"):
                row.review_at = fields["review_at"]
        if entry["kind"] == "job":
            row.jobber_id, row.jobber_number = fields["jobber_id"], fields["jobber_number"]
            row.jobber_url = fields["jobber_url"] or row.jobber_url
            if fields["contract_amount"] is not None:
                _put(row, "contract_amount", fields["contract_amount"], fill_only)
            quote = jb.quote_fields(entry["raw"]["quote"]) if entry["raw"].get("quote") else None
            if fields["quote_jobber_id"]:
                row.jobber_quote_id = fields["quote_jobber_id"]
        else:
            quote = fields if entry["kind"] == "quote" else None
            if entry["kind"] == "request" or (quote and not row.jobber_url):
                row.jobber_url = fields["jobber_url"] or row.jobber_url
        if quote:
            row.jobber_quote_id = quote["jobber_id"]
            row.jobber_quote_number = quote["number"]
            row.jobber_quote_status = quote["quote_status"]
            row.jobber_quote_total = quote["total"]
        request_raw = entry["raw"].get("request")
        if request_raw:
            row.jobber_request_id = request_raw.get("id") or row.jobber_request_id
        if entry["kind"] == "job":
            detail = {"job": dict((k, fields[k]) for k in ("jobber_number", "salesperson", "job_type", "line_items", "visits", "invoices"))}
        else:
            detail = {}
        if quote:
            detail["quote"] = {k: quote[k] for k in ("number", "quote_status", "total", "salesperson", "line_items", "jobber_url")}
        detail["raw"] = entry["raw"]
        row.jobber_raw = json.dumps(detail, default=str)
        row.jobber_synced_at = now
        touched.append(row)
    db.session.commit()
    # stamp again after the save, so nothing just imported counts as "edited here" next time
    stamp = datetime.utcnow()
    for row in list(client_for.values()) + touched:
        row.jobber_synced_at = row.updated_at = stamp         # set together: any edit after this counts as "edited here"
    db.session.commit()
    return plan["counts"]



# ---------------- Jobber on a timer, and Send to Jobber (1.72.0) ----------------
# Reading: "Update from Jobber" can run by itself every few hours (Setting jobber `auto_hours`, JOBBER_AUTO_CHOICES; off by default),
# started from a page request like the release check. Writing: a client edited here whose name, company or address no longer matches
# Jobber is listed under "Changes for Jobber"; only a person's Send to Jobber (one client) calls jobber.client_edit. Nothing else writes.

JOBBER_AUTO_CHOICES = (0, 1, 2, 4, 8, 24)
JOBBER_LOOK_EVERY = timedelta(minutes=5)
_jobber_memory = {"looked": None}
JOBBER_SENDABLE = (("first_name", "firstName", "First name"), ("last_name", "lastName", "Last name"),
                   ("company_name", "companyName", "Company"))
JOBBER_ADDRESS = (("address_line1", "street1", "Street"), ("address_line2", "street2", "Street 2"), ("city", "city", "City"),
                  ("state", "province", "State"), ("postal_code", "postalCode", "ZIP"))
JOBBER_BY_HAND = (("email", "Email"), ("phone", "Phone"))


class JobberWrite(db.Model):
    """1.72.0: one change a person sent to Jobber (or tried to): who, when, what was sent, and Jobber's answer. Never deleted."""
    id = db.Column(db.Integer, primary_key=True)
    client_id = db.Column(db.Integer, db.ForeignKey("client.id"), nullable=False, index=True)
    jobber_id = db.Column(db.String(80), nullable=False, default="")
    sent_json = db.Column(db.Text, nullable=False, default="{}")
    status = db.Column(db.String(20), nullable=False, default="sent")        # sent · failed
    error = db.Column(db.String(400), nullable=False, default="")
    by_user_id = db.Column(db.Integer, db.ForeignKey("user.id"), nullable=True)
    created_at = db.Column(db.DateTime, default=datetime.utcnow, nullable=False)
    client = db.relationship("Client")
    by = db.relationship("User")


def jobber_auto_hours():
    try:
        hours = int(jobber_setting("auto_hours", "0") or 0)
    except ValueError:
        return 0
    return hours if hours in JOBBER_AUTO_CHOICES else 0


def jobber_auto_due(now=None):
    """True when the automatic update should start now."""
    hours = jobber_auto_hours()
    if not hours or not jobber_connected() or jobber_pull_state().get("status") == "running":
        return False
    now = now or datetime.utcnow()
    try:
        last = datetime.fromisoformat(jobber_setting("auto_at")) if jobber_setting("auto_at") else None
    except ValueError:
        last = None
    return last is None or now - last >= timedelta(hours=hours)


def jobber_auto_start(now=None):
    """Start an automatic Update from Jobber (read only) in the background. True when it started."""
    if not jobber_auto_due(now):
        return False
    by = "Automatic (every %d hour%s)" % (jobber_auto_hours(), "" if jobber_auto_hours() == 1 else "s")
    put_jobber_setting("auto_at", (now or datetime.utcnow()).isoformat(timespec="seconds"), commit=False)
    put_jobber_setting("pull", {"status": "running", "started_at": datetime.utcnow().isoformat(timespec="seconds"), "by": by,
                                "log": ["Starting…"], "update": True})
    threading.Thread(target=_jobber_pull_worker, args=(by, True), daemon=True).start()
    return True


@app.before_request
def jobber_poll():
    """While anyone is using the site, look every few minutes whether the automatic Jobber update is due."""
    if not current_user.is_authenticated or request.endpoint in (None, "static") or request.method != "GET":
        return
    now = datetime.utcnow()
    if _jobber_memory["looked"] and now - _jobber_memory["looked"] < JOBBER_LOOK_EVERY:
        return
    _jobber_memory["looked"] = now
    try:
        jobber_auto_start(now)
    except Exception:  # noqa: BLE001 — never stops the page
        db.session.rollback()


@app.route("/settings/jobber/auto", methods=["POST"])
@login_required
def jobber_auto_save():
    check_csrf()
    try:
        hours = int(request.form.get("auto_hours", "0") or 0)
    except ValueError:
        hours = -1
    if hours not in JOBBER_AUTO_CHOICES:
        abort(400)
    put_jobber_setting("auto_hours", str(hours))
    flash("Jobber will be read every %d hour%s (read only: nothing is written to Jobber)." % (hours, "" if hours == 1 else "s")
          if hours else "Automatic updates from Jobber are off: press Update from Jobber when you want one.", "success")
    return redirect(url_for("jobber_page") + "#auto")


def jobber_changes(data):
    """Clients edited here since the last pull whose details no longer match Jobber's (from the pulled data). Each:
    {client, jobber_id, rows: [(label, here, jobber)], send: {...jobber names}, by_hand: [(label, here, jobber)]}."""
    if not data:
        return []
    handled = jobber_json("handled")
    raw_by_id = {raw.get("id"): raw for raw in data.get("clients") or [] if raw.get("id")}
    clients = (Client.query.options(db.lazyload(Client.jobs)).filter(Client.jobber_id != "", Client.jobber_synced_at.isnot(None),
               Client.updated_at > Client.jobber_synced_at).order_by(Client.updated_at.desc()).limit(200).all())
    out = []
    for client in clients:
        raw = raw_by_id.get(client.jobber_id)
        if raw is None or handled.get(str(client.id)) == client.updated_at.isoformat():
            continue
        there = jb.client_fields(raw)
        rows, send, address, by_hand = [], {}, {}, []
        for ours, theirs, label in JOBBER_SENDABLE:
            here = (getattr(client, ours) or "").strip()
            if here and here != there.get(ours, ""):
                rows.append((label, here, there.get(ours, ""))); send[theirs] = here
        if any((getattr(client, ours) or "").strip() != there.get(ours, "") for ours, _t, _l in JOBBER_ADDRESS) and (client.address_line1 or "").strip():
            for ours, theirs, label in JOBBER_ADDRESS:
                here = (getattr(client, ours) or "").strip()
                address[theirs] = here
                if here != there.get(ours, ""):
                    rows.append((label, here, there.get(ours, "")))
            send["billingAddress"] = address
        for ours, label in JOBBER_BY_HAND:
            here = (getattr(client, ours) or "").strip()
            if here and here != there.get(ours, ""):
                by_hand.append((label, here, there.get(ours, "")))
        if rows or by_hand:
            out.append({"client": client, "jobber_id": client.jobber_id, "rows": rows, "send": send, "by_hand": by_hand,
                        "url": there.get("jobber_url", "")})
    return out


def jobber_mark_handled(client):
    handled = jobber_json("handled")
    handled[str(client.id)] = client.updated_at.isoformat()
    put_jobber_setting("handled", handled, commit=False)


@app.route("/settings/jobber/send/<int:client_id>", methods=["POST"])
@login_required
def jobber_send_client(client_id):
    """Send to Jobber: one client's name, company and billing address, because a person pressed the button for that client."""
    check_csrf()
    back = url_for("jobber_page") + "#changes"
    if request.form.get("confirm") != "1":
        flash("Tick “Yes, change this client in Jobber” first.", "error")
        return redirect(back)
    client = db.get_or_404(Client, client_id)
    change = next((c for c in jobber_changes(jobber_pulled()) if c["client"].id == client.id), None)
    if change is None or not change["send"]:
        flash("Nothing to send for %s: Jobber already has it, or Update from Jobber first." % client.full_name, "error")
        return redirect(back)
    by_id, jobber_id, send = current_user.id, client.jobber_id, change["send"]
    db.session.commit()                                   # never hold the database while Jobber answers
    try:
        sent = jb.client_edit(jobber_session(), jobber_id, send)
    except jb.JobberError as exc:
        db.session.add(JobberWrite(client_id=client_id, jobber_id=jobber_id, sent_json=json.dumps(send), status="failed",
                                   error=str(exc)[:400], by_user_id=by_id))
        db.session.commit()
        flash("Jobber didn't take it: %s" % exc, "error")
        return redirect(back)
    client = db.session.get(Client, client_id)
    db.session.add(JobberWrite(client_id=client_id, jobber_id=jobber_id, sent_json=json.dumps(sent), status="sent", by_user_id=by_id))
    jobber_mark_handled(client)
    db.session.commit()
    flash("Changed %s in Jobber: %s." % (client.full_name, ", ".join(sorted(sent))), "success")
    return redirect(back)


@app.route("/settings/jobber/keep/<int:client_id>", methods=["POST"])
@login_required
def jobber_keep_here(client_id):
    """Not for Jobber: keep this client's edit here only."""
    check_csrf()
    client = db.get_or_404(Client, client_id)
    jobber_mark_handled(client)
    db.session.commit()
    flash("Kept %s's change here only. Jobber was not touched." % client.full_name, "success")
    return redirect(url_for("jobber_page") + "#changes")


@app.route("/settings/jobber")
@login_required
def jobber_page():
    state = jobber_pull_state()
    data = jobber_pulled() if state.get("status") == "done" else None
    plan = jobber_plan(data) if data else None
    schedule_plan = jobber_schedule_plan(data) if data else None
    return render_template("jobber.html", schedule_plan=schedule_plan, expenses_plan=jobber_expenses_plan(data) if data else None,
                           last_update=jobber_json("last_update"), site_users=User.query.order_by(User.username).all(),
                           last_schedule_import=jobber_json("last_schedule_import"), client_id=jobber_setting("client_id"), has_secret=bool(jobber_secret("client_secret")),
                           connected=jobber_connected(), account=jobber_json("account"), callback_url=jobber_callback_url(),
                           state=state, plan=plan, data=data, last_import=jobber_json("last_import"), status_labels=JOB_STATUS_LABELS,
                           missing=(data or {}).get("missing") or [], changes=jobber_changes(data), auto_hours=jobber_auto_hours(),
                           auto_choices=JOBBER_AUTO_CHOICES, auto_at=jobber_setting("auto_at"),
                           writes=JobberWrite.query.order_by(JobberWrite.created_at.desc()).limit(30).all())


@app.route("/settings/jobber/keys", methods=["POST"])
@login_required
def jobber_keys():
    check_csrf()
    client_id = "".join(request.form.get("client_id", "").split())
    secret = "".join(request.form.get("client_secret", "").split())
    if not client_id or not (secret or jobber_secret("client_secret")):
        flash("Paste both the Client ID and the Client Secret from your app in Jobber's Developer Center.", "error")
        return redirect(url_for("jobber_page"))
    if client_id != jobber_setting("client_id"):
        put_jobber_secret("tokens", "", commit=False)          # a different app: connect again
    put_jobber_setting("client_id", client_id, commit=False)
    if secret:
        put_jobber_secret("client_secret", secret, commit=False)
    db.session.commit()
    return redirect(url_for("jobber_connect"))


@app.route("/settings/jobber/connect")
@login_required
def jobber_connect():
    if not jobber_setting("client_id"):
        flash("Save the Client ID and Secret first.", "error")
        return redirect(url_for("jobber_page"))
    session["jobber_state"] = secrets.token_urlsafe(24)
    return redirect(jb.authorize_url(jobber_setting("client_id"), jobber_callback_url(), session["jobber_state"]))


@app.route("/settings/jobber/callback")
@login_required
def jobber_callback():
    expected = session.pop("jobber_state", "")
    if request.args.get("error"):
        flash("Jobber did not connect: %s" % (request.args.get("error_description") or request.args.get("error")), "error")
        return redirect(url_for("jobber_page"))
    if not expected or not secrets.compare_digest(expected, request.args.get("state", "")):
        flash("That sign-in link was stale. Press Connect with Jobber again.", "error")
        return redirect(url_for("jobber_page"))
    try:
        tokens = jb.exchange(jobber_setting("client_id"), jobber_secret("client_secret"), request.args.get("code", ""), jobber_callback_url())
        put_jobber_secret("tokens", json.dumps(tokens))
        sess = jobber_session()
        account = (sess.gql("{ account { id name } }") or {}).get("account") or {}
        put_jobber_setting("account", {"name": account.get("name", ""), "connected_at": datetime.utcnow().isoformat(timespec="seconds"),
                                       "by": current_user.username})
        flash("Connected to Jobber%s." % ((" (" + account["name"] + ")") if account.get("name") else ""), "success")
    except jb.JobberError as exc:
        flash(str(exc), "error")
    return redirect(url_for("jobber_page"))


@app.route("/settings/jobber/disconnect", methods=["POST"])
@login_required
def jobber_disconnect():
    check_csrf()
    put_jobber_secret("tokens", "", commit=False)
    put_jobber_setting("account", "{}", commit=False)
    db.session.commit()
    flash("Jobber disconnected. Everything already imported stays.", "success")
    return redirect(url_for("jobber_page"))


@app.route("/settings/jobber/pull", methods=["POST"])
@login_required
def jobber_pull():
    check_csrf()
    if not jobber_connected():
        flash("Connect Jobber first: it takes a Client ID and Secret from Jobber's Developer Center.", "error")
        return redirect(url_for("jobber_page"))
    if jobber_pull_state().get("status") == "running":
        flash("A pull is already running.", "error")
        return redirect(url_for("jobber_page"))
    put_jobber_setting("pull", {"status": "running", "started_at": datetime.utcnow().isoformat(timespec="seconds"),
                                "by": current_user.username, "log": ["Starting…"]})
    threading.Thread(target=_jobber_pull_worker, args=(current_user.username,), daemon=True).start()
    return redirect(url_for("jobber_page"))


@app.route("/settings/jobber/status")
@login_required
def jobber_status():
    state = jobber_pull_state()
    return jsonify({"status": state.get("status", ""), "log": state.get("log", [])[-6:], "error": state.get("error", "")})


@app.route("/settings/jobber/import", methods=["POST"])
@login_required
def jobber_import():
    check_csrf()
    data = jobber_pulled()
    if data is None:
        flash("Pull from Jobber first.", "error")
        return redirect(url_for("jobber_page"))
    backup = rel.backup_database(os.path.join(basedir, "instance", "app.db"), RELEASE_BACKUPS, "before-jobber-import")
    try:
        counts = jobber_apply(data)
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        flash("The import stopped and nothing was saved (%s: %s)." % (exc.__class__.__name__, exc), "error")
        return redirect(url_for("jobber_page"))
    put_jobber_setting("last_import", {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": current_user.username,
                                       "counts": counts, "backup": os.path.basename(backup) if backup else ""})
    flash("Imported from Jobber: %d new clients, %d new jobs, %d updated." % (
        counts["clients_new"], counts["jobs_new"], counts["clients_update"] + counts["clients_link"] + counts["clients_fill"] +
        counts["jobs_update"] + counts["jobs_fill"]), "success")
    return redirect(url_for("jobber_page"))


# ---------------- Schedule & time from Jobber ----------------
# After a pull, the Jobber page offers "Bring over schedule & time": each Jobber visit goes on the schedule (when, who), a job
# with nobody assigned gets the person who worked it most, and each Jobber time sheet entry becomes a clock-in / clock-out on
# that person's timesheet, on its job. Jobber people are matched to site users by name (fixable on the page). Everything keeps
# its Jobber id, so bringing it over again never doubles anything; a visit or time entry already here is left as it is.

def _name_key(text):
    return re.sub(r"[^a-z]", "", (text or "").lower())


def jobber_people(data):
    """Every person Jobber names (visit crews and time sheets), with their hours and visits: {name: {"seconds", "visits"}}."""
    people = {}
    for raw in (data or {}).get("jobs") or []:
        for visit in jb.job_fields(raw)["visits"]:
            for name in visit.get("people") or []:
                people.setdefault(name, {"seconds": 0, "visits": 0, "entries": 0})["visits"] += 1
    for raw in (data or {}).get("timesheets") or []:
        entry = jb.timesheet_fields(raw)
        if entry["person"]:
            row = people.setdefault(entry["person"], {"seconds": 0, "visits": 0, "entries": 0})
            row["seconds"] += entry["seconds"]; row["entries"] += 1
    return people


def jobber_people_map(names):
    """{Jobber name: user id or 0 (left out)}: what was set on the Jobber page, else a match by name (username = full name,
    first name, or first name + last initial, ignoring case and spaces)."""
    saved = jobber_json("people")
    users = User.query.all()
    by_key = {}
    for user in users:
        by_key.setdefault(_name_key(user.username), user.id)
    found = {}
    for name in names:
        if name in saved:
            found[name] = int(saved[name] or 0)
            continue
        parts = name.split()
        tries = [_name_key(name)] + ([_name_key(parts[0]), _name_key(parts[0] + parts[-1][:1])] if parts else [])
        found[name] = next((by_key[k] for k in tries if k and k in by_key), 0)
    return found


def jobber_schedule_plan(data):
    """What "Bring over schedule & time" would do, without changing anything."""
    people = jobber_people(data)
    mapping = jobber_people_map(list(people))
    local_jobs = {j.jobber_id: j for j in Job.query.filter(Job.jobber_id != "").all()}
    have_visits = {v.jobber_id for v in JobScheduleVisit.query.filter(JobScheduleVisit.jobber_id != "").all()}
    have_time = {c.jobber_id for c in ClockSession.query.filter(ClockSession.jobber_id != "").all()}
    visit_job = {}
    counts = {"visits_new": 0, "visits_here": 0, "visits_no_job": 0, "assign": 0, "time_new": 0, "time_here": 0, "time_unmatched": 0,
              "time_open": 0, "seconds_new": 0}
    for raw in data.get("jobs") or []:
        fields = jb.job_fields(raw)
        job = local_jobs.get(fields["jobber_id"])
        for visit in fields["visits"]:
            if visit.get("jobber_id"):
                visit_job[visit["jobber_id"]] = fields["jobber_id"]
            if job is None:
                counts["visits_no_job"] += 1
            elif visit.get("jobber_id") and visit["jobber_id"] in have_visits:
                counts["visits_here"] += 1
            else:
                counts["visits_new"] += 1
        if job is not None and not job.assigned_user_id and any(mapping.get(n) for v in fields["visits"] for n in v.get("people") or []):
            counts["assign"] += 1
    for raw in data.get("timesheets") or []:
        entry = jb.timesheet_fields(raw)
        if not entry["jobber_id"] or not entry["start"]:
            continue
        if entry["jobber_id"] in have_time:
            counts["time_here"] += 1
        elif not entry["end"]:
            counts["time_open"] += 1
        elif not mapping.get(entry["person"]):
            counts["time_unmatched"] += 1
        else:
            counts["time_new"] += 1; counts["seconds_new"] += entry["seconds"]
    return {"people": people, "mapping": mapping, "counts": counts, "visit_job": visit_job,
            "has_timesheets": "timesheets" in data and "timesheets" not in (data.get("missing") or []),
            "refused": (data.get("refused") or {}).get("timesheets", "")}


def jobber_schedule_apply(data):
    """Bring over Jobber's visits (the schedule, who was assigned) and time sheets (who worked, how long). Returns counts."""
    plan = jobber_schedule_plan(data)
    mapping = plan["mapping"]
    local_jobs = {j.jobber_id: j for j in Job.query.filter(Job.jobber_id != "").all()}
    have_visits = {v.jobber_id: v for v in JobScheduleVisit.query.filter(JobScheduleVisit.jobber_id != "").all()}
    have_time = {c.jobber_id for c in ClockSession.query.filter(ClockSession.jobber_id != "").all()}
    users = {u.id: u for u in User.query.all()}
    done = {"visits": 0, "assigned": 0, "time": 0, "seconds": 0}
    for raw in data.get("jobs") or []:
        fields = jb.job_fields(raw)
        job = local_jobs.get(fields["jobber_id"])
        if job is None:
            continue
        worked = {}
        for index, visit in enumerate(fields["visits"]):
            key = visit.get("jobber_id") or f"{fields['jobber_id']}:{visit.get('start') or index}"
            ids = [mapping[n] for n in visit.get("people") or [] if mapping.get(n)]
            for uid in ids:
                worked[uid] = worked.get(uid, 0) + 1
            if key in have_visits:
                continue
            row = JobScheduleVisit(job=job, jobber_id=key, title=(visit.get("title") or "")[:180], start_at=jb.parse_time(visit.get("start")),
                                   end_at=jb.parse_time(visit.get("end")), completed_at=jb.parse_time(visit.get("completed")),
                                   people_json=json.dumps(visit.get("people") or []), user_ids_json=json.dumps(ids))
            db.session.add(row)
            have_visits[key] = row
            done["visits"] += 1
        if not job.assigned_user_id and worked:
            job.assigned_user_id = max(worked, key=lambda uid: (worked[uid], -uid))
            done["assigned"] += 1
    for raw in data.get("timesheets") or []:
        entry = jb.timesheet_fields(raw)
        uid = mapping.get(entry["person"])
        if not entry["jobber_id"] or entry["jobber_id"] in have_time or not entry["start"] or not entry["end"] or not uid or uid not in users:
            continue
        session_row = ClockSession(user_id=uid, clock_in=entry["start"], clock_out=entry["end"], jobber_id=entry["jobber_id"],
                                   notes=("From Jobber" + (": " + entry["note"] if entry["note"] else ""))[:255])
        db.session.add(session_row)
        job = local_jobs.get(entry["job_jobber_id"] or plan["visit_job"].get(entry["visit_jobber_id"], ""))
        if job is not None:
            session_row.visits.append(JobVisit(job=job, started_at=entry["start"], ended_at=entry["end"], notes="From Jobber",
                                               hourly_rate=users[uid].hourly_rate or 0))
        have_time.add(entry["jobber_id"])
        done["time"] += 1; done["seconds"] += entry["seconds"]
    db.session.commit()
    return done


RECEIPT_TYPES = {b"%PDF": ".pdf", b"\x89PNG": ".png", b"\xff\xd8\xff": ".jpg", b"GIF8": ".gif", b"RIFF": ".webp"}


def _receipt_extension(body):
    return next((ext for magic, ext in RECEIPT_TYPES.items() if body.startswith(magic)), "")


def jobber_expenses_plan(data):
    """What bringing over Jobber's job expenses and line-item costs would do."""
    local_jobs = {j.jobber_id: j for j in Job.query.filter(Job.jobber_id != "").all()}
    have = {e.jobber_id for e in Expense.query.filter(Expense.jobber_id != "").all()}
    counts = {"expenses_new": 0, "expenses_here": 0, "expenses_no_job": 0, "total_new": 0.0, "receipts": 0, "materials_fill": 0}
    for raw in data.get("expenses") or []:
        entry = jb.expense_fields(raw)
        if not entry["jobber_id"]:
            continue
        if entry["jobber_id"] in have:
            counts["expenses_here"] += 1
        elif entry["job_jobber_id"] not in local_jobs:
            counts["expenses_no_job"] += 1
        else:
            counts["expenses_new"] += 1; counts["total_new"] += entry["total"]
            counts["receipts"] += 1 if entry["receipt_url"] else 0
    for raw in data.get("jobs") or []:
        job = local_jobs.get(raw.get("id") or "")
        if job is not None and not job.material_cost and jb.line_item_cost(jb.job_fields(raw)["line_items"]):
            counts["materials_fill"] += 1
    return {"counts": counts, "has_expenses": "expenses" in data and "expenses" not in (data.get("missing") or []),
            "refused": (data.get("refused") or {}).get("expenses", "")}


def jobber_expenses_apply(data, by_username=""):
    """Jobber's expenses on jobs become Expenses on those jobs (category Materials direct job, so they count as the job's
    materials), with their receipts downloaded; a job with no material cost gets its line items' cost. Never doubles."""
    local_jobs = {j.jobber_id: j for j in Job.query.filter(Job.jobber_id != "").all()}
    have = {e.jobber_id for e in Expense.query.filter(Expense.jobber_id != "").all()}
    mapping = jobber_people_map(list({jb.expense_fields(r)["person"] for r in data.get("expenses") or []} - {""}))
    fallback = User.query.filter_by(username=by_username).first() or User.query.join(Role).filter(Role.is_admin.is_(True)).order_by(User.id).first()
    folder = os.path.join(app.static_folder, "uploads", "receipts")
    done = {"expenses": 0, "total": 0.0, "receipts": 0, "receipts_missed": 0, "materials": 0}
    for raw in data.get("expenses") or []:
        entry = jb.expense_fields(raw)
        job = local_jobs.get(entry["job_jobber_id"])
        if not entry["jobber_id"] or entry["jobber_id"] in have or job is None:
            continue
        submitter = db.session.get(User, mapping.get(entry["person"]) or 0) or fallback
        notes = " · ".join(filter(None, [entry["description"], "From Jobber" + (f" ({entry['person']})" if entry["person"] else "")]))
        expense = Expense(job=job, submitted_by_user_id=submitter.id, vendor=entry["title"] or "Jobber expense", total=entry["total"],
                          category="Materials direct job", reimbursable=False, notes=notes, expense_date=entry["date"] or date.today(),
                          jobber_id=entry["jobber_id"])
        if entry["receipt_url"]:
            body = jb.download(entry["receipt_url"])
            extension = _receipt_extension(body) if body else ""
            if extension:
                os.makedirs(folder, exist_ok=True)
                name = f"{secrets.token_hex(8)}-jobber-receipt{extension}"
                with open(os.path.join(folder, name), "wb") as handle:
                    handle.write(body)
                expense.receipt_filename = name
                done["receipts"] += 1
            else:
                done["receipts_missed"] += 1
                expense.notes = (expense.notes + " · Receipt in Jobber: " + entry["receipt_url"])[:4000]
        db.session.add(expense)
        have.add(entry["jobber_id"])
        done["expenses"] += 1; done["total"] += entry["total"]
    for raw in data.get("jobs") or []:
        job = local_jobs.get(raw.get("id") or "")
        cost = jb.line_item_cost(jb.job_fields(raw)["line_items"]) if job is not None else 0
        if job is not None and not job.material_cost and cost:
            job.material_cost = cost
            done["materials"] += 1
    db.session.commit()
    return done


def jobber_update_all(data, by_username):
    """Update from Jobber, after its pull: import, schedule & time, expenses & materials. Backed up first. Returns a summary."""
    backup = rel.backup_database(os.path.join(basedir, "instance", "app.db"), RELEASE_BACKUPS, "before-jobber-update")
    counts = jobber_apply(data)
    schedule = jobber_schedule_apply(data)
    money = jobber_expenses_apply(data, by_username)
    summary = {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": by_username, "backup": os.path.basename(backup) if backup else "",
               "clients_new": counts["clients_new"], "jobs_new": counts["jobs_new"],
               "refreshed": counts["clients_update"] + counts["clients_link"] + counts["clients_fill"] + counts["jobs_update"] + counts["jobs_fill"],
               "visits": schedule["visits"], "assigned": schedule["assigned"], "time": schedule["time"], "hours": round(schedule["seconds"] / 3600, 1),
               "expenses": money["expenses"], "expense_total": round(money["total"], 2), "receipts": money["receipts"],
               "receipts_missed": money["receipts_missed"], "materials": money["materials"]}
    put_jobber_setting("last_update", summary)
    put_jobber_setting("last_import", {"at": summary["at"], "by": by_username, "counts": counts, "backup": summary["backup"]})
    return summary


@app.route("/settings/jobber/update", methods=["POST"])
@login_required
def jobber_update():
    """Update from Jobber: one click pulls and brings over everything new (clients, jobs, schedule, time, expenses)."""
    check_csrf()
    back = request.form.get("next", "")
    back = back if back.startswith("/") and not back.startswith("//") else url_for("jobber_page")
    if not jobber_connected():
        flash("Connect Jobber first: it takes a Client ID and Secret from Jobber's Developer Center.", "error")
        return redirect(url_for("jobber_page"))
    if jobber_pull_state().get("status") == "running":
        flash("Jobber is already being read. Wait for it to finish.", "error")
        return redirect(back)
    put_jobber_setting("pull", {"status": "running", "started_at": datetime.utcnow().isoformat(timespec="seconds"),
                                "by": current_user.username, "log": ["Starting…"], "update": True})
    threading.Thread(target=_jobber_pull_worker, args=(current_user.username, True), daemon=True).start()
    return redirect(url_for("jobber_page"))


@app.route("/settings/jobber/expenses-import", methods=["POST"])
@login_required
def jobber_expenses_import():
    check_csrf()
    data = jobber_pulled()
    if data is None:
        flash("Pull from Jobber first.", "error")
        return redirect(url_for("jobber_page"))
    rel.backup_database(os.path.join(basedir, "instance", "app.db"), RELEASE_BACKUPS, "before-jobber-expenses")
    done = jobber_expenses_apply(data, current_user.username)
    flash("From Jobber: %d job expenses ($%.2f), %d receipts saved, %d jobs got a material cost." % (done["expenses"], done["total"], done["receipts"], done["materials"]), "success")
    return redirect(url_for("jobber_page") + "#jobber-expenses")


@app.route("/settings/jobber/people", methods=["POST"])
@login_required
def jobber_people_save():
    """Who each Jobber person is on this site (or leave them out)."""
    check_csrf()
    names, chosen = request.form.getlist("jobber_name"), request.form.getlist("user_id")
    valid = {u.id for u in User.query.all()}
    saved = jobber_json("people")
    for name, value in zip(names, chosen):
        uid = int(value) if str(value).isdigit() else 0
        saved[name[:120]] = uid if uid in valid else 0
    put_jobber_setting("people", saved)
    flash("Saved who's who.", "success")
    return redirect(url_for("jobber_page") + "#jobber-schedule")


@app.route("/settings/jobber/schedule-import", methods=["POST"])
@login_required
def jobber_schedule_import():
    check_csrf()
    data = jobber_pulled()
    if data is None:
        flash("Pull from Jobber first.", "error")
        return redirect(url_for("jobber_page"))
    backup = rel.backup_database(os.path.join(basedir, "instance", "app.db"), RELEASE_BACKUPS, "before-jobber-schedule")
    try:
        done = jobber_schedule_apply(data)
    except Exception as exc:  # noqa: BLE001
        db.session.rollback()
        flash("It stopped and nothing was saved (%s: %s)." % (exc.__class__.__name__, exc), "error")
        return redirect(url_for("jobber_page") + "#jobber-schedule")
    put_jobber_setting("last_schedule_import", {"at": datetime.utcnow().isoformat(timespec="seconds"), "by": current_user.username,
                                                "done": done, "backup": os.path.basename(backup) if backup else ""})
    flash("From Jobber: %d visits put on the schedule, %d jobs assigned, %d time entries (%.1f hours) put on timesheets." % (
        done["visits"], done["assigned"], done["time"], done["seconds"] / 3600), "success")
    return redirect(url_for("jobber_page") + "#jobber-schedule")


# ---------------- Generators ----------------
import generators as gen


@app.route("/generators/sizing", methods=["GET", "POST"])
@login_required
def generator_sizing():
    values = request.form if request.method == "POST" else request.args
    result = gen.size(values) if values.get("calculate") or request.method == "POST" else None
    if request.method == "POST":
        check_csrf()
        job = db.session.get(Job, request.form.get("job_id", type=int) or 0)
        if job is None:
            flash("Choose the job to save this sizing to.", "error")
        else:
            model = result["model"]["model"] if result["model"] else ""
            summary = (f"Needs {result['required_kw']:g} kW: NEC 220.82 calculated load {result['total_va']:,} VA ({result['total_amps']:g} A at 240 V)"
                       + (f", {result['generator_va']:,} VA on the generator with load management" if result["inputs"]["managed"] else "") + ". "
                       + (f"Recommended: {result['model']['description']} ({model}, {result['model']['rated_kw']:g} kW on "
                          f"{'propane' if result['inputs']['fuel'] == 'lp' else 'natural gas'})." if model else "Larger than the air-cooled range."))
            saved = {key: value for key, value in result["inputs"].items() if key != "managed"}
            saved.update({f"managed_{key}": "on" for key in result["inputs"]["managed"]})      # reopens with the same boxes ticked
            db.session.add(GeneratorSizing(job=job, inputs_json=json.dumps(saved), required_kw=result["required_kw"], model=model,
                                           summary=summary, created_by=current_user))
            db.session.commit()
            flash(f"Saved the sizing to job #{job.job_number} {job.title}.", "success")
            return redirect(url_for("job_detail", job_id=job.id) + "#generator-sizing")
    jobs, linked = generator_jobs(values)
    defaults = gen.read_inputs(values)
    step = 4 if result else min(max(values.get("step", type=int) or 1, 1), 3)      # the slide to open on
    return render_template("generator_sizing.html", result=result, fields=gen.FIELDS, choices=gen.CHOICES, values=defaults, step=step,
                           appliances=gen.APPLIANCES, models=gen.KOHLER_MODELS, jobs=jobs, linked_job=linked, selected_job=linked.id if linked else None,
                           appliance_groups=GENERATOR_APPLIANCE_GROUPS)


# The Appliances slide's groups (every appliance in generators.APPLIANCES lands in one; a new one falls in "More").
GENERATOR_APPLIANCE_GROUPS = [
    ("kitchen", "Kitchen", ("dishwasher", "disposal", "microwave", "range", "cooktop", "oven", "freezer")),
    ("laundry", "Laundry & water heating", ("dryer", "water_heater", "tankless")),
    ("motors", "Pumps & motors", ("furnace_blower", "well_pump", "sump_pump", "pool_pump", "garage_door", "central_vac")),
    ("big", "Big extras", ("ev_charger", "hot_tub")),
]


@app.route("/generators/sizing/estimate")
@login_required
def generator_sizing_estimate():
    """The load so far, for the slides before Results: the same calculation as Size the generator (generators.size)."""
    result = gen.size(request.args)
    return jsonify({"total_va": result["total_va"], "generator_va": result["generator_va"], "required_kw": result["required_kw"],
                    "starting_kva": result["starting_kw"], "model": result["model"]["model"] if result["model"] else "",
                    "managed": result["with_load_management"]["shed"]})


def generator_context(job):
    """What Generators -> Sizing and Upgrading saved on this job, in words for Caden (the newest of each), or None."""
    if not getattr(job, "id", None):
        return None
    parts = []
    sizing = job.generator_sizings[0] if job.generator_sizings else None
    if sizing:
        i = sizing.inputs
        parts.append(f"GENERATOR SIZING (saved {sizing.created_at:%b %-d, %Y}, NEC 220.82 load calculation): {sizing.summary} "
                     f"Fuel: {'propane' if i.get('fuel') == 'lp' else 'natural gas'}; electric service: {i.get('service_amps', '200')} A.")
    upgrade = job.generator_upgrades[0] if job.generator_upgrades else None
    if upgrade:
        try:
            if not upgrade.inputs.get("old") or not upgrade.inputs.get("new"):
                raise ValueError("the saved upgrade has no units")
            result = gen.upgrade(upgrade.inputs)
            parts.append(f"GENERATOR UPGRADE (saved {upgrade.created_at:%b %-d, %Y}):\n" + gen.upgrade_brief(result)
                         + "\nQuote everything under Needs work, and always the removal and haul-away of the old unit.")
        except Exception:  # noqa: BLE001  (a saved upgrade that no longer reads still gives its summary)
            app.logger.warning("Generator upgrade %s could not be read for Caden; using its summary", upgrade.id)
            parts.append(f"GENERATOR UPGRADE (saved {upgrade.created_at:%b %-d, %Y}): {upgrade.summary}")
    return "\n\n".join(parts) or None


def generator_jobs(values):
    """(open jobs to pick from, the job this page is linked to) for Generators -> Sizing / Upgrading; nothing without Jobs."""
    if not current_user.can("view_jobs"):
        return [], None
    jobs = Job.query.filter(~Job.status.in_(["completed", "declined"]), Job.archived_at.is_(None)).order_by(Job.updated_at.desc()).limit(200).all()
    try:
        linked = db.session.get(Job, int(values.get("job_id") or 0))
    except (TypeError, ValueError):
        linked = None
    return jobs, linked


# ---------------- Generators -> Upgrading ----------------
# The generator there now and the one going in, then one table: each row is something on the job (wire, ground, conduit, gas
# pipe, meter or tank, transfer switch, pad, ...), with what is there now (typed, or assumed to be what the old unit needed)
# and what the new unit needs, green when it is fine and red when it needs work (generators.upgrade_table). Food for thought
# below, Ask Caleb, and a searchable job to save it to. Quoting stays on Generate Quote, where Caden reads what was saved.
UPGRADE_STATE = (list(gen.UPGRADE_FIELDS) + ["old", "new"] + [f"{side}_{suffix}" for side in ("old", "new") for suffix in gen.OTHER_FIELDS]
                 + list(gen.UPGRADE_CHOICES))


def upgrade_state(values, with_job=True):
    """The page's inputs, to carry in hidden fields and links (nothing else). A saved upgrade keeps them without the job."""
    names = UPGRADE_STATE + (["job_id"] if with_job else [])
    return {name: values.get(name) for name in names if values.get(name) not in (None, "")}


def job_label(job):
    return f"#{job.job_number} · {job.client.full_name if job.client else ''} · {job.title}"


def job_from_form(values):
    """The job picked in a searchable job box: its id, or the "#number" at the start of what was typed."""
    try:
        job = db.session.get(Job, int(values.get("job_id") or 0))
    except (TypeError, ValueError):
        job = None
    if job is None:
        match = re.match(r"\s*#?(\d+)", str(values.get("job") or ""))
        job = Job.query.filter_by(job_number=int(match.group(1))).first() if match else None
    return job


@app.route("/generators/upgrade")
@login_required
def generator_upgrade():
    values = request.args
    calculated = bool(values.get("calculate"))
    result = gen.upgrade(values)                      # the rows are always there to fill in; their answers show once calculated
    answer = None
    asked = request.args.get("asked", type=int)
    if asked:
        row = db.session.get(CalebMessage, asked)
        answer = row if row and row.user_id == current_user.id and row.role == "assistant" else None
    groups = {}
    for row in gen.UPGRADE_MODELS:
        groups.setdefault(row["brand"], []).append(row)
    jobs, linked = generator_jobs(values)
    return render_template("generator_upgrade.html", result=result, calculated=calculated, table=gen.upgrade_table(result),
                           inputs=gen.read_upgrade(values), groups=groups, fields=gen.UPGRADE_FIELDS, choices=gen.UPGRADE_CHOICES,
                           other_fields=gen.OTHER_FIELDS, state=upgrade_state(values), answer=answer, jobs=jobs, linked_job=linked,
                           job_label=job_label, caleb_ready=bool(OpenAI is not None and os.environ.get("OPENAI_API_KEY")))


def _upgrade_summary(result):
    old, new = result["old"], result["new"]
    work = [row["label"] for row in gen.upgrade_table(result) if row["status"] == "bad"]
    return (f"{old['brand']} {old['model']} to {new['brand']} {new['model']}: {result['wire_new']['size']} AWG {result['wire_new']['material']}, "
            f"{result['gas_new']['size'] or 'over 2'} in gas ({'LP' if result['inputs']['fuel'] == 'lp' else 'NG'})."
            + (f" Needs work: {', '.join(work)}." if work else " Everything there can stay."))


@app.route("/generators/upgrade/save", methods=["POST"])
@login_required
def generator_upgrade_save():
    check_csrf()
    job = job_from_form(request.form)
    if job is None or not current_user.can("view_jobs"):
        flash("Pick the job to add this upgrade to (start typing its number, client or title).", "error")
        return redirect(url_for("generator_upgrade", calculate=1, **upgrade_state(request.form, with_job=False)) + "#save")
    result = gen.upgrade(request.form)
    db.session.add(GeneratorUpgrade(job=job, inputs_json=json.dumps(upgrade_state(request.form, with_job=False)), summary=_upgrade_summary(result),
                                    created_by=current_user))
    db.session.commit()
    flash(f"Added the upgrade to job #{job.job_number} {job.title}. Generate Quote for that job and Caden will use it.", "success")
    return redirect(url_for("job_detail", job_id=job.id) + "#generator-upgrade")


@app.route("/generators/upgrade/ask", methods=["POST"])
@login_required
def generator_upgrade_ask():
    check_csrf()
    state = upgrade_state(request.form)
    question = request.form.get("question", "").strip()[:2000]
    if not question:
        return redirect(url_for("generator_upgrade", calculate=1, **state) + "#ask")
    result = gen.upgrade(request.form)
    label = f"{result['old']['brand']} {result['old']['model']} to {result['new']['brand']} {result['new']['model']}"
    db.session.add(CalebMessage(user_id=current_user.id, role="user", content=f"{question}\n(About the generator upgrade: {label})")); db.session.commit()
    agent = caleb_agent()
    looked = []
    if agent is None or not agent.active or OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        answer = "I'm not connected right now, so call Caleb for this one. Your question was saved."
    else:
        try:
            answer, looked = ask_caleb(current_user, [{"role": "user", "content": "About this generator upgrade (worked out by the Upgrading page):\n"
                                                       + gen.upgrade_brief(result) + "\n\nQuestion: " + question}])
            answer = answer or "I couldn't put an answer together. Try asking another way, or call Caleb."
        except Exception as error:  # noqa: BLE001
            app.logger.exception("Caleb upgrade question failed")
            answer = f"I couldn't answer that just now. {describe_ai_error(error)}"
    row = CalebMessage(user_id=current_user.id, role="assistant", content=answer, looked_up="\n".join(looked))
    db.session.add(row); db.session.commit()
    return redirect(url_for("generator_upgrade", calculate=1, asked=row.id, **state) + "#ask")


# ---------------- Ask Caleb ----------------
# The team's first stop for help, before calling Caleb himself: electrical work and the code Pennsylvania enforces
# (2020 NEC), Kohler generators, and everything in this software about clients, jobs, quotes, services and prices.
# He reads the records through the tools below, only what the person asking may see (their role's permissions),
# and never changes anything. Admins teach him more under Settings -> AI agents -> Caleb (knowledge and reference files).

CALEB_IDENTITY = ("You are Caleb, Power House Electrical Solutions' in-house electrical expert and helper. Employees ask you first, "
                  "before calling Caleb (the owner) on the phone. Be practical, safe and plain-spoken, like a master electrician "
                  "talking to his own crew and office staff.")
CALEB_PROMPT = """Answer like a master electrician who also knows this company's software inside out.
- Electrical work and code: Pennsylvania enforces the 2020 National Electrical Code (NFPA 70) through the Uniform Construction Code. Cite the article or section (for example "NEC 210.8(A)") when you state a code requirement. Say when the township or inspector (the AHJ) may have local amendments, and when you are not sure of an exact section, say so instead of guessing.
- Kohler generators: sizing, models, fuel, transfer switches, placement and clearances, maintenance. For a sizing, use the size_generator tool, which is the same math as the Generators -> Sizing page, and point them to that page.
- This company: look records up with the tools before you answer anything about a client, a job, a quote, a service or a price. Never guess a name, number, status or price; if a tool finds nothing, say so. Mention jobs as "Job #<number>" so they link.
- Safety first: never coach live work that should be de-energized. When something is dangerous, a judgment call for the owner, a warranty or a pricing decision, or beyond what you can confirm, tell them it is worth calling Caleb.
- Keep answers short: a direct answer first, then the few details that matter. Plain text, short paragraphs and simple "- " lists. No markdown headings, tables or bold."""
CALEB_HISTORY = 16
CALEB_TOOL_ROUNDS = 6
CALEB_LIMIT = 8
CALEB_EXAMPLES = (
    "What does Premium mean on our quotes?",
    "What size wire and breaker for a 48 A EV charger?",
    "Which Kohler generator for a 2,600 sq ft home with a 4-ton A/C on natural gas?",
    "Where are we on the Smith job?",
    "Where does GFCI protection have to go in a kitchen remodel?",
)


def caleb_agent():
    return AiAgent.query.filter(db.func.lower(AiAgent.name) == "caleb").first()


def caleb_company_facts(user):
    """What Caleb knows about this company without looking anything up."""
    lines = [
        "HOW QUOTES WORK HERE",
        "A quote offers the client options in tiers, lowest to highest; the office picks how many (1 to 10). Six options are "
        + ", ".join(QUOTE_TIERS) + "; three are " + ", ".join(THREE_OPTION_TIERS) + "; four are " + ", ".join(TIERS_FOR[4]) + ". Each higher tier adds scope or uses a better product than the one below. Caden (the quoting AI) "
        "builds the options from the Services library and the Pricing Sheet; a person confirms the quote and presents it.",
        "Words on a quote: \"Premium installation of ...\" (or \"Premium replacement of ...\") means the upgraded product or higher-quality "
        "version, offered in the higher tiers. \"Turnkey installation of ...\" means a complete new install we supply, wire and finish. "
        "\"Replacement of ...\" swaps old for new, \"Upgrade of ...\" improves what is there, \"Safety inspection of ...\" is checking and testing. "
        "Labor, setup, cleanup, travel and disposal are always included and never listed.",
        "Client-facing names: GFCI = water-protection receptacle/breaker, AFCI = fire-protection breaker, SPD = whole-home surge protector, "
        "tamper-resistant = child-safe receptacle, interlock = generator safety switch, load center = electrical panel.",
        "",
        "JOBS",
        "Statuses: " + "; ".join(label for _, label in JOB_STATUSES) + ".",
        "The Jobs page groups them: In the works (before a quote), Quoted (a confirmed quote waiting on the client), Active (approved, "
        "scheduled or in progress) and Completed (completed or declined). Many clients and jobs are pulled from Jobber.",
        "",
        "WHERE THINGS ARE IN THE SOFTWARE",
        "Quoting -> Generate Quote (Caden builds tiered options), Pricing Sheet (material prices, Cooper prices), Labor Calculator (Mike, labor "
        "times), Services. Clients & Jobs -> Clients, Jobs, Schedule. Sales -> Onsite Checklist (site visits on jobs in the works), Reviews. "
        "Time Tracking -> Time Clock, Timesheet. Bookkeeping -> Tasking (Brendon), Training (Darwin). Generators -> Sizing. Settings is admins only.",
        "",
        "KOHLER AIR-COOLED MODELS ON THE SIZING PAGE (kW on LP / natural gas)",
    ]
    lines += ["- %s: %g / %g kW (%s)" % (model, lp, ng, description) for model, lp, ng, description in gen.KOHLER_MODELS]
    lines.append("Above the largest of these: load management or a Kohler liquid-cooled unit (the 24RCLA and up), sized with Kohler or the distributor.")
    if user.can("view_pricing"):
        lines += ["", "Company labor rate: $%.2f per hour." % get_labor_rate()]
    return "\n".join(lines)


def caleb_tools(user):
    """The look-ups this person's role allows (OpenAI function tools)."""
    def tool(name, description, properties, required=None):
        return {"type": "function", "name": name, "description": description, "strict": True,
                "parameters": {"type": "object", "properties": properties, "required": required or list(properties), "additionalProperties": False}}
    text = {"type": "string"}
    number = {"type": "integer"}
    tools = [tool("size_generator", "Size a Kohler home standby generator with the NEC 220.82 load calculation (the Generators -> Sizing page): "
                  "appliance fields are how many of each. Give only what you know; leave other numbers null for the page's defaults.",
                  {name: {"type": ["number", "null"], "description": label} for name, (label, *_rest) in gen.FIELDS.items()}
                  | {name: {"type": ["string", "null"], "enum": [value for value, _ in options] + [None]} for name, options in gen.CHOICES.items()})]
    if user.can("view_clients"):
        tools.append(tool("find_clients", "Search clients by name, company, phone, email, address or tag.", {"query": text}))
        tools.append(tool("client_details", "One client's contact details, notes and jobs.", {"client_id": number}))
    if user.can("view_jobs"):
        tools.append(tool("find_jobs", "Search jobs by job number, title, description, client name or address. group narrows to a Jobs tab.",
                          {"query": text, "group": {"type": "string", "enum": ["any", "in_works", "quoted", "active", "completed"]}}))
        tools.append(tool("job_details", "One job: status, client, address, notes, dates, its quotes and their options, site visits and generator sizings.",
                          {"job_id": number}))
    if user.can("view_services"):
        tools.append(tool("find_services", "Search the Services library (what we sell, its parts and labor hours).", {"query": text}))
    if user.can("view_pricing"):
        tools.append(tool("find_price_items", "Search the Pricing Sheet (materials: price, unit, labor hours, Cooper part number).", {"query": text}))
    return tools


def _caleb_words(query):
    return [word for word in re.split(r"\s+", str(query or "").strip()) if word][:6]


def _caleb_client_row(client):
    return {"client_id": client.id, "name": client.full_name, "phone": client.phone, "email": client.email,
            "address": client.primary_address, "tags": client.tag_list, "jobs": len(client.jobs)}


def _caleb_job_row(job):
    return {"job_id": job.id, "job_number": job.job_number, "title": job.title, "client": job.client.full_name if job.client else "",
            "status": job.status_label, "group": job.bucket, "address": job.job_address,
            "updated": job.updated_at.strftime("%Y-%m-%d") if job.updated_at else ""}


def caleb_run_tool(name, args, user):
    """Run one look-up for this person. Read only; a look-up their role does not allow answers with a refusal."""
    allowed = {tool["name"] for tool in caleb_tools(user)}
    if name not in allowed:
        return {"error": "This person's role cannot see that, so do not answer it from guesswork."}
    args = args if isinstance(args, dict) else {}
    if name == "size_generator":
        values = {key: value for key, value in args.items() if value is not None}
        values["calculate"] = "1"
        result = gen.size(values)
        return {"method": "NEC 220.82 optional dwelling calculation, generator per NEC 702.4(B)", "needs_kw": result["required_kw"],
                "calculated_load_va": result["total_va"], "calculated_amps": result["total_amps"], "starting_check_kva": result["starting_kw"],
                "recommended": result["model"], "managed_loads": result["with_load_management"]["shed"],
                "transfer_switch_amps": result["transfer_switch_amps"], "notes": result["notes"],
                "steps": [{"step": number, "load": label, "how": how, "va": round(value), "nec": ref} for number, label, how, value, ref in result["steps"]],
                "page": url_for("generator_sizing")}
    if name == "find_clients":
        query = Client.query
        for word in _caleb_words(args.get("query")):
            like = f"%{word}%"
            query = query.filter(db.or_(Client.first_name.ilike(like), Client.last_name.ilike(like), Client.company_name.ilike(like),
                                        Client.phone.ilike(like), Client.email.ilike(like), Client.address_line1.ilike(like),
                                        Client.city.ilike(like), Client.tags.ilike(like)))
        rows = query.order_by(Client.last_name, Client.first_name).limit(CALEB_LIMIT).all()
        return {"clients": [_caleb_client_row(client) for client in rows]} if rows else {"clients": [], "note": "No client matches."}
    if name == "client_details":
        client = db.session.get(Client, int(args.get("client_id") or 0))
        if client is None:
            return {"error": "No such client."}
        row = _caleb_client_row(client)
        row.update({"other_contacts": client.other_contacts, "notes": client.notes[:2000], "lead_source": client.lead_source,
                    "other_addresses": [prop.text for prop in client.properties],
                    "job_list": [_caleb_job_row(job) for job in client.jobs[:20]] if user.can("view_jobs") else "This role cannot see jobs."})
        return row
    if name == "find_jobs":
        query = Job.query.join(Client, Job.client_id == Client.id)
        for word in _caleb_words(args.get("query")):
            like = f"%{word.lstrip('#')}%"
            conditions = [Job.title.ilike(like), Job.description.ilike(like), Client.first_name.ilike(like), Client.last_name.ilike(like),
                          Client.company_name.ilike(like), Job.address_line1.ilike(like), Job.city.ilike(like)]
            if word.lstrip("#").isdigit():
                conditions.append(Job.job_number == int(word.lstrip("#")))
            query = query.filter(db.or_(*conditions))
        jobs = query.order_by(Job.updated_at.desc()).limit(200).all()
        group = args.get("group") or "any"
        if group != "any":
            jobs = [job for job in jobs if job.bucket == group]
        jobs = jobs[:CALEB_LIMIT]
        return {"jobs": [_caleb_job_row(job) for job in jobs]} if jobs else {"jobs": [], "note": "No job matches."}
    if name == "job_details":
        job = db.session.get(Job, int(args.get("job_id") or 0))
        if job is None:
            return {"error": "No such job."}
        row = _caleb_job_row(job)
        prices = user.can("view_quoting")
        row.update({
            "description": job.description[:3000], "internal_notes": job.internal_notes[:2000],
            "assigned_to": job.assigned_user.username if job.assigned_user else "",
            "site_review": job.review_at.strftime("%Y-%m-%d %H:%M") if job.review_at else "",
            "quote_presentation": job.quote_presentation_at.strftime("%Y-%m-%d %H:%M") if job.quote_presentation_at else "",
            "work_start": job.work_start_date.isoformat() if job.work_start_date else "", "duration_days": job.duration_days,
            "client_phone": job.client.phone if job.client and user.can("view_clients") else "",
            "jobber": {"quote_number": job.jobber_quote_number, "quote_status": job.jobber_quote_status,
                       "quote_total": job.jobber_quote_total if prices else None} if job.jobber_id or job.jobber_quote_id else None,
            "quotes": [{"status": quote.status, "revision": quote.revision, "title": quote.title,
                        "created": quote.created_at.strftime("%Y-%m-%d"),
                        "options": [{"tier": option.tier, "title": option.title, "description": option.description, "bullets": option.bullets,
                                     "total": round(option.total, 2) if prices else "hidden for this role",
                                     "chosen": bool(job.material_order and job.material_order.quote_option_id == option.id)}
                                    for option in quote.options]} for quote in job.quotes[:4]],
            "site_visits": [{"date": visit.updated_at.strftime("%Y-%m-%d"), "observations": visit.observations[:1500],
                             "client_priorities": visit.client_priorities[:800]} for visit in job.inspections[:3]],
            "generator_sizings": [sizing.summary for sizing in job.generator_sizings[:3]],
            "page": url_for("job_detail", job_id=job.id),
        })
        return row
    if name == "find_services":
        query = Service.query
        for word in _caleb_words(args.get("query")):
            like = f"%{word}%"
            query = query.filter(db.or_(Service.name.ilike(like), Service.category.ilike(like), Service.description.ilike(like)))
        prices = user.can("view_pricing")
        return {"services": [{"name": service.name, "category": service.category, "description": service.description[:600],
                              "example_quantity": service.example_quantity, "labor_hours": service.labor_hours,
                              "parts": [item.name for item in service.items][:15],
                              "example_total": round(service.example_total, 2) if prices else "hidden for this role"}
                             for service in query.order_by(Service.name).limit(CALEB_LIMIT).all()]}
    if name == "find_price_items":
        query = PriceItem.query.filter_by(active=True)
        for word in _caleb_words(args.get("query")):
            like = f"%{word}%"
            query = query.filter(db.or_(PriceItem.name.ilike(like), PriceItem.category.ilike(like), PriceItem.cooper_part_number.ilike(like)))
        return {"items": [{"name": item.name, "category": item.category, "unit": item.unit, "price": item.price,
                           "labor_hours_per_unit": item.labor_hours_per_unit, "cooper_part_number": item.cooper_part_number,
                           "unconfirmed": item.category == UNCONFIRMED}
                          for item in query.order_by(PriceItem.name).limit(CALEB_LIMIT).all()]}
    return {"error": "Unknown look-up."}


def _caleb_item(item):
    dump = getattr(item, "model_dump", None)
    return dump(exclude_none=True) if callable(dump) else item


def _caleb_describe(name, args):
    if name == "size_generator":
        return "Sized a generator"
    detail = args.get("query") or args.get("job_id") or args.get("client_id") or ""
    return {"find_clients": "Searched clients", "client_details": "Read a client", "find_jobs": "Searched jobs", "job_details": "Read a job",
            "find_services": "Searched services", "find_price_items": "Searched the Pricing Sheet"}.get(name, name) + (f": {detail}" if detail else "")


def ask_caleb(user, history):
    """Caleb's answer to the last message in history, and what he looked at."""
    if OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        raise RuntimeError("The OpenAI API is not configured.")
    agent = caleb_agent()
    instructions = f"""{build_agent_context(agent)}

The person asking is {user.username} (role: {user.role.name if user.role else 'none'}). Today is {datetime.utcnow():%B %d, %Y}.
Look-ups you have are limited to what this person's role may see; if they ask for something you cannot look up, say their role cannot see it.

{caleb_company_facts(user)}"""
    tools = caleb_tools(user) + [{"type": "web_search"}]
    client = OpenAI()
    model = os.environ.get("OPENAI_MODEL", "gpt-5-mini")
    conversation = list(history)
    looked = []
    for _ in range(CALEB_TOOL_ROUNDS):
        try:
            response = client.responses.create(model=model, instructions=instructions, input=conversation, tools=tools)
        except Exception as error:  # noqa: BLE001
            if not any(tool.get("type") == "web_search" for tool in tools) or "web_search" not in str(error):
                raise
            tools = [tool for tool in tools if tool.get("type") != "web_search"]       # this account or model has no web search
            response = client.responses.create(model=model, instructions=instructions, input=conversation, tools=tools)
        calls = [item for item in (getattr(response, "output", None) or []) if getattr(item, "type", "") == "function_call"]
        if any(getattr(item, "type", "") == "web_search_call" for item in (getattr(response, "output", None) or [])):
            looked.append("Searched the web")
        if not calls:
            return (response.output_text or "").strip(), looked
        conversation += [_caleb_item(item) for item in response.output]
        for call in calls:
            try:
                args = json.loads(call.arguments or "{}")
            except ValueError:
                args = {}
            try:
                result = caleb_run_tool(call.name, args, user)
            except Exception:  # noqa: BLE001
                app.logger.exception("Caleb look-up %s failed", call.name)
                result = {"error": "That look-up failed."}
            looked.append(_caleb_describe(call.name, args))
            conversation.append({"type": "function_call_output", "call_id": call.call_id, "output": json.dumps(result, default=str)[:30000]})
    response = client.responses.create(model=model, instructions=instructions, tool_choice="none", tools=tools,
                                       input=conversation + [{"role": "user", "content": "Answer now with what you found."}])
    return (response.output_text or "").strip(), looked


def caleb_links(text):
    """Escape an answer and link every "Job #N" the reader may open."""
    html = str(escape(text or ""))
    if not (current_user.is_authenticated and current_user.can("view_jobs")):
        return Markup(html)
    numbers = {int(n) for n in re.findall(r"Job #(\d+)", html)}
    jobs = {job.job_number: job.id for job in Job.query.filter(Job.job_number.in_(numbers)).all()} if numbers else {}
    return Markup(re.sub(r"Job #(\d+)", lambda m: f'<a href="{url_for("job_detail", job_id=jobs[int(m.group(1))])}">{m.group(0)}</a>'
                         if int(m.group(1)) in jobs else m.group(0), html))


app.jinja_env.filters["caleb_links"] = caleb_links


@app.route("/caleb")
@login_required
def caleb_page():
    messages = CalebMessage.query.filter_by(user_id=current_user.id, cleared=False).order_by(CalebMessage.created_at, CalebMessage.id).all()[-60:]
    agent = caleb_agent()
    ready = bool(OpenAI is not None and os.environ.get("OPENAI_API_KEY") and agent and agent.active)
    return render_template("caleb.html", messages=messages, ready=ready, agent=agent, examples=CALEB_EXAMPLES,
                           sees=[label for permission, label in (("view_clients", "clients"), ("view_jobs", "jobs and quotes"),
                                                                 ("view_services", "services"), ("view_pricing", "prices"))
                                 if current_user.can(permission)])


@app.route("/caleb/ask", methods=["POST"])
@login_required
def caleb_ask():
    check_csrf()
    question = request.form.get("question", "").strip()[:4000]
    if not question:
        return redirect(url_for("caleb_page"))
    db.session.add(CalebMessage(user_id=current_user.id, role="user", content=question)); db.session.commit()
    agent = caleb_agent()
    looked = []
    if agent is None or not agent.active or OpenAI is None or not os.environ.get("OPENAI_API_KEY"):
        answer = "I'm not connected right now (the AI connection or my settings are off), so call Caleb for this one. Your question was saved."
    else:
        rows = CalebMessage.query.filter_by(user_id=current_user.id, cleared=False).order_by(CalebMessage.created_at.desc(), CalebMessage.id.desc()).limit(CALEB_HISTORY).all()[::-1]
        try:
            answer, looked = ask_caleb(current_user, [{"role": row.role, "content": row.content} for row in rows])
            answer = answer or "I couldn't put an answer together. Try asking another way, or call Caleb."
        except Exception as error:  # noqa: BLE001
            app.logger.exception("Ask Caleb failed")
            answer = f"I couldn't answer that just now. {describe_ai_error(error)}"
    db.session.add(CalebMessage(user_id=current_user.id, role="assistant", content=answer, looked_up="\n".join(looked)))
    db.session.commit()
    return redirect(url_for("caleb_page") + "#latest")


@app.route("/caleb/new", methods=["POST"])
@login_required
def caleb_new():
    check_csrf()
    CalebMessage.query.filter_by(user_id=current_user.id, cleared=False).update({"cleared": True}, synchronize_session=False)
    db.session.commit()
    return redirect(url_for("caleb_page"))


# ---------------- Releases (Settings -> Releases) ----------------
# Builds come straight from GitHub onto the live site; there is no test site.
# The newest build on the branch goes live by itself (GitHub's webhook, or a look
# every few minutes while someone is using the site). Any older build can be put
# back by hand: a rollback, which pauses auto-deploy until it is switched back on.
# The machinery lives in releases.py; this block owns the order things happen in.

import releases as rel

RELEASE_DIR = os.path.join(basedir, "instance", "releases")
RELEASE_BUILDS = os.path.join(RELEASE_DIR, "builds")
RELEASE_BACKUPS = os.path.join(basedir, "instance", "backups")
RELEASE_INFO = os.path.join(basedir, "instance", "release.json")
RELEASE_LOOK_EVERY = timedelta(minutes=5)
RELEASE_SOURCES = {"auto": "Auto-deploy", "manual": "Deployed by hand", "rollback": "Rollback", "snapshot": "Restore"}
_release_lock = rel.Lock(os.path.join(RELEASE_DIR, "deploy.lock"))
_release_memory = {"looked": None, "builds": None, "builds_at": None}


def release_setting(key, default=""):
    row = db.session.get(CompanySetting, "releases_" + key)
    return row.value if row and row.value is not None else default


def put_release_setting(key, value, commit=True):
    row = db.session.get(CompanySetting, "releases_" + key) or CompanySetting(key="releases_" + key)
    row.value = str(value)
    db.session.add(row)
    if commit:
        db.session.commit()


def release_secret(key):
    stored = release_setting(key)
    if not stored:
        return ""
    try:
        return supplier_cipher().decrypt(stored.encode("ascii")).decode("utf-8")
    except (InvalidToken, ValueError):
        return ""


def put_release_secret(key, value, commit=True):
    put_release_setting(key, supplier_cipher().encrypt(value.encode("utf-8")).decode("ascii") if value else "", commit)


def release_conn():
    return release_secret("token"), release_setting("repo"), release_setting("branch", "main") or "main"


def release_connected():
    token, repo, _branch = release_conn()
    return bool(token and repo)


def release_live():
    return Release.query.filter_by(status="live").order_by(Release.finished_at.desc()).first()


def release_running():
    """The deploy in progress, if any. One left 'running' for over 30 minutes died with its worker."""
    running = Release.query.filter_by(status="running").order_by(Release.started_at.desc()).first()
    if running and datetime.utcnow() - running.started_at > timedelta(minutes=30):
        running.status, running.finished_at = "failed", datetime.utcnow()
        running.message = (running.message + "\n" if running.message else "") + "Stopped without finishing (the web worker restarted)."
        db.session.commit()
        return None
    return running


def release_auto_on():
    return release_setting("auto", "1") == "1"


def release_info():
    try:
        with open(RELEASE_INFO, encoding="utf-8") as handle:
            data = json.load(handle)
            return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _asset_version():
    info = release_info()
    if info.get("sha"):
        return info["sha"][:7]
    try:
        return str(int(os.path.getmtime(os.path.join(basedir, "static", "css", "style.css"))))
    except OSError:
        return "1"


ASSET_VERSION = _asset_version()     # appended to CSS/JS links so a deploy never shows stale styling
app.jinja_env.globals["asset_version"] = ASSET_VERSION


def _release_log(release, line):
    release.message = (release.message + "\n" if release.message else "") + line
    db.session.commit()


def start_release(sha, source, by_label, zip_path="", meta=None):
    """Record the deploy and run it in the background. Returns (release or None, sentence)."""
    running = release_running()
    if running:
        return None, "A deploy is already running (%s, started %s UTC). Wait for it to finish." % (
            running.title or running.short, running.started_at.strftime("%-I:%M %p"))
    if _release_lock.busy():
        _release_lock.clear()            # no deploy is marked running, so this lock was left by a stopped worker
    meta = meta or {}
    release = Release(sha=sha or "", source=source, by_label=by_label[:120], status="running", zip_path=zip_path,
                      title=(meta.get("title") or "")[:250], notes=meta.get("notes") or "", author=(meta.get("author") or "")[:120],
                      committed_at=meta.get("date"), started_at=datetime.utcnow())
    db.session.add(release)
    db.session.commit()
    worker = threading.Thread(target=_release_worker, args=(release.id,), daemon=True)
    worker.start()
    return release, "Deploying %s…" % (release.title or release.short)


def _release_worker(release_id):
    with app.app_context():
        release = db.session.get(Release, release_id)
        if release is None:
            return
        others = Release.query.filter(Release.status == "running", Release.id != release.id).count()
        if not others:
            _release_lock.clear()        # nothing else is deploying: any lock here is left over
        if not _release_lock.acquire():
            release.status, release.finished_at = "failed", datetime.utcnow()
            _release_log(release, "Another deploy was already running, so this one did not start.")
            return
        staged = ""
        try:
            staged = _release_deploy(release)
        except (rel.ReleaseError, OSError, ValueError, zipfile.BadZipFile) as exc:
            db.session.rollback()
            release = db.session.get(Release, release_id)
            release.status, release.finished_at = "failed", datetime.utcnow()
            _release_log(release, "Not deployed: %s" % exc)
        except Exception as exc:  # noqa: BLE001 — a deploy never takes the web worker down
            db.session.rollback()
            release = db.session.get(Release, release_id)
            release.status, release.finished_at = "failed", datetime.utcnow()
            _release_log(release, "Not deployed: unexpected %s: %s" % (exc.__class__.__name__, exc))
        finally:
            if staged:
                shutil.rmtree(staged, ignore_errors=True)
            _release_lock.release()
        # Reload last, with the lock already let go: on PythonAnywhere the reload restarts this very worker,
        # so nothing after it can be relied on to run.
        release = db.session.get(Release, release_id)
        if release is not None and release.status == "live":
            _release_log(release, "Reloading the web app…")
            ok, said = rel.reload_web_app(release_setting("wsgi_path"))
            _release_log(release, said)


def _release_deploy(release):
    """Download, check, back up, copy, record, reload. Nothing live changes until the build has passed its checks."""
    token, repo, _branch = release_conn()
    if release.zip_path and os.path.isfile(release.zip_path):
        zip_path = release.zip_path
    else:
        if not release.sha:
            raise rel.ReleaseError("That snapshot's zip is no longer on the server.")
        zip_path = rel.download(token, repo, release.sha, RELEASE_BUILDS)
        release.zip_path = zip_path
    _release_log(release, "Build downloaded." if release.sha else "Snapshot found.")
    staged = rel.stage(zip_path, RELEASE_DIR)
    release.version = rel.read_version(staged)
    _release_log(release, "Build checked: every Python file compiles.")

    # The very first deploy from GitHub keeps the code that was uploaded by hand, so it can be put back.
    if not Release.query.filter(Release.status.in_(("live", "replaced"))).first():
        snapshot = rel.snapshot_code(basedir, os.path.join(RELEASE_BUILDS, "before-github.zip"))
        db.session.add(Release(source="snapshot", status="replaced", title="Code that was live before GitHub releases",
                               by_label="Saved automatically", zip_path=snapshot, started_at=datetime.utcnow(),
                               finished_at=datetime.utcnow(), message="Saved before the first deploy from GitHub."))
        _release_log(release, "Saved the code that was live before GitHub releases (it can be restored below).")

    release.db_backup = rel.backup_database(os.path.join(basedir, "instance", "app.db"), RELEASE_BACKUPS,
                                            "before-" + (release.version or release.short))
    if release.db_backup:
        _release_log(release, "Database backed up: instance/backups/%s" % os.path.basename(release.db_backup))

    if rel.file_hash(os.path.join(staged, "requirements.txt")) != rel.file_hash(os.path.join(basedir, "requirements.txt")):
        _release_log(release, "requirements.txt changed: installing packages…")
        ok, output = rel.pip_install(staged)
        _release_log(release, ("Packages installed." if ok else "Package install failed:\n" + output))
        if not ok:
            raise rel.ReleaseError("the packages in requirements.txt could not be installed; the live site was not changed.")

    try:
        previous = json.loads(release_setting("manifest", "[]") or "[]")
    except ValueError:
        previous = []
    changed, removed, manifest = rel.sync(staged, basedir, previous)
    release.files_changed, release.files_removed = changed, removed
    put_release_setting("manifest", json.dumps(manifest), commit=False)
    for other in Release.query.filter(Release.status == "live", Release.id != release.id).all():
        other.status = "replaced"
    release.status, release.finished_at = "live", datetime.utcnow()
    with open(RELEASE_INFO, "w", encoding="utf-8") as handle:
        json.dump({"sha": release.sha, "version": release.version, "title": release.title, "release_id": release.id,
                   "deployed_at": release.finished_at.isoformat(timespec="seconds")}, handle, indent=1)
    _release_log(release, "%d file%s updated, %d removed." % (changed, "" if changed == 1 else "s", removed))
    return staged


def release_check(by_label="GitHub", force=False):
    """Look at the branch; put its newest build live when auto-deploy is on. Returns a sentence. Never raises."""
    token, repo, branch = release_conn()
    if not (token and repo):
        return "GitHub is not connected yet."
    put_release_setting("looked_at", datetime.utcnow().isoformat(timespec="seconds"))
    if release_setting("hook_id") and release_setting("hook_events") != "2":
        try:
            rel.upgrade_hook(token, repo, release_setting("hook_id"))
            put_release_setting("hook_events", "2")
        except rel.ReleaseError:
            pass                                 # the token cannot edit webhooks: the regular check still works
    try:
        newest = rel.head(token, repo, branch)
    except rel.ReleaseError as exc:
        put_release_setting("error", str(exc))
        return str(exc)
    put_release_setting("error", "")
    _release_memory["builds_at"] = None
    live = release_live()
    if live and live.sha == newest["sha"]:
        return "The live site already runs the newest build (%s)." % newest["short"]
    if not release_auto_on() and not force:
        return "A newer build is on GitHub (%s). Auto-deploy is paused, so it is waiting for you." % newest["short"]
    if not force and Release.query.filter_by(sha=newest["sha"], status="failed", source="auto").first():
        return "The newest build (%s) already failed to deploy; it will not be retried by itself." % newest["short"]
    try:
        ok, why = rel.passed(token, repo, newest["sha"], branch)
    except rel.ReleaseError as exc:
        put_release_setting("error", str(exc))
        return str(exc)
    if not ok:
        put_release_setting("waiting", "%s: %s" % (newest["short"], why))
        return "The newest build (%s) is waiting: %s. Only builds whose tests passed go live by themselves." % (newest["short"], why)
    put_release_setting("waiting", "")
    release, said = start_release(newest["sha"], "auto", by_label, meta=newest)
    return said


def _release_check_in_background(by_label):
    def run():
        with app.app_context():
            try:
                release_check(by_label)
            except Exception:  # noqa: BLE001
                db.session.rollback()
    threading.Thread(target=run, daemon=True).start()


@app.before_request
def release_poll():
    """While anyone is using the site, look at GitHub every few minutes (the webhook is the quick way)."""
    if not current_user.is_authenticated or request.endpoint in (None, "static", "releases_status"):
        return
    now = datetime.utcnow()
    if _release_memory["looked"] and now - _release_memory["looked"] < RELEASE_LOOK_EVERY:
        return
    _release_memory["looked"] = now
    if not release_connected() or not release_auto_on():
        return
    try:
        last = datetime.fromisoformat(release_setting("looked_at")) if release_setting("looked_at") else None
    except ValueError:
        last = None
    if last and now - last < RELEASE_LOOK_EVERY:
        return
    put_release_setting("looked_at", now.isoformat(timespec="seconds"))
    _release_check_in_background("Auto-deploy (regular check)")


def release_builds(force=False):
    """The branch's builds, newest first, remembered for a minute. (builds, error)."""
    token, repo, branch = release_conn()
    if not (token and repo):
        return [], ""
    now = datetime.utcnow()
    if not force and _release_memory["builds_at"] and now - _release_memory["builds_at"] < timedelta(seconds=60):
        return _release_memory["builds"], ""
    try:
        builds = rel.list_builds(token, repo, branch)
    except rel.ReleaseError as exc:
        return [], str(exc)
    try:
        badges = rel.test_badges(token, repo, branch)
    except rel.ReleaseError:
        badges = {}
    for build in builds:
        build["tests"] = badges.get(build["sha"], "")
    _release_memory["builds"], _release_memory["builds_at"] = builds, now
    return builds, ""


@app.route("/settings/releases")
@login_required
def releases_page():
    wsgi = release_setting("wsgi_path")
    if not wsgi or not os.path.isfile(wsgi):
        found = rel.find_wsgi(request.host)
        if found != wsgi:
            put_release_setting("wsgi_path", found)
            wsgi = found
    running = release_running()
    live = release_live()
    builds, builds_error = release_builds(force=request.args.get("refresh") == "1")
    history = Release.query.order_by(Release.started_at.desc()).limit(40).all()
    by_sha = {}
    for row in sorted(history, key=lambda r: r.started_at):
        if row.sha:
            by_sha[row.sha] = row
    live_index = next((i for i, b in enumerate(builds) if live and b["sha"] == live.sha), None)
    for index, build in enumerate(builds):
        last = by_sha.get(build["sha"])
        build["last_status"] = last.status if last else ""
        build["last_message"] = last.message.splitlines()[-1] if last and last.message else ""
        if live and build["sha"] == live.sha:
            build["place"] = "live"
        elif live_index is None:
            build["place"] = "newest" if index == 0 else "older"
        else:
            build["place"] = "newer" if index < live_index else "older"
    token, repo, branch = release_conn()
    return render_template("releases.html", live=live, running=running, builds=builds, builds_error=builds_error,
                           history=history, sources=RELEASE_SOURCES, connected=bool(token and repo), repo=repo, branch=branch,
                           token_hint=("ends in " + token[-4:]) if len(token) >= 8 else ("saved" if token else ""),
                           auto_on=release_auto_on(), paused_note=release_setting("paused_note"),
                           hook_on=bool(release_setting("hook_id")), hook_url=url_for("releases_github_hook", _external=True, _scheme="https"),
                           looked_at=release_setting("looked_at"), check_error=release_setting("error"), wsgi_path=wsgi,
                           waiting=release_setting("waiting"),
                           newer_waiting=bool(builds and live and builds[0]["sha"] != live.sha), info=release_info())


@app.route("/settings/releases/status")
@login_required
def releases_status():
    running = release_running()
    live = release_live()
    latest = Release.query.order_by(Release.started_at.desc()).first()
    return jsonify({"running": bool(running), "live": live.short if live else "",
                    "log": (running or latest).message.splitlines()[-8:] if (running or latest) else [],
                    "latest_status": latest.status if latest else ""})


@app.route("/settings/releases/connect", methods=["POST"])
@login_required
def releases_connect():
    check_csrf()
    repo = rel.clean_repo(request.form.get("repo", ""))
    branch = (request.form.get("branch", "") or "main").strip() or "main"
    token = "".join(request.form.get("token", "").split())
    if not repo:
        flash("The repository is owner/name, like 19rhouseknecht/Powerhouse.", "error")
        return redirect(url_for("releases_page"))
    old_token, old_repo, _old_branch = release_conn()
    token = token or old_token
    if not token:
        flash("Paste a GitHub token to connect.", "error")
        return redirect(url_for("releases_page"))
    try:
        found = rel.gh("GET", "/repos/{repo}", token, repo)
    except rel.ReleaseError as exc:
        flash(str(exc), "error")
        return redirect(url_for("releases_page"))
    if old_repo and old_repo != repo and release_setting("hook_id"):
        try:
            rel.delete_hook(old_token, old_repo, release_setting("hook_id"))
        except rel.ReleaseError:
            pass
        put_release_setting("hook_id", "", commit=False)
    put_release_secret("token", token, commit=False)
    put_release_setting("repo", found.get("full_name") or repo, commit=False)
    put_release_setting("branch", branch, commit=False)
    secret = release_secret("hook_secret") or secrets.token_hex(24)
    put_release_secret("hook_secret", secret, commit=False)
    db.session.commit()
    said = "Connected to %s (%s)." % (found.get("full_name") or repo, branch)
    try:
        hook_id = rel.create_hook(token, repo, url_for("releases_github_hook", _external=True, _scheme="https"), secret,
                                  release_setting("hook_id"))
        put_release_setting("hook_id", hook_id)
        put_release_setting("hook_events", "2")
        said += " GitHub will tell this site the moment a new build lands."
    except rel.ReleaseError as exc:
        put_release_setting("hook_id", "")
        said += " No instant webhook (%s) — the site will still look every few minutes." % str(exc).rstrip(".")
    _release_memory["builds_at"] = None
    flash(said, "success")
    return redirect(url_for("releases_page"))


@app.route("/settings/releases/disconnect", methods=["POST"])
@login_required
def releases_disconnect():
    check_csrf()
    token, repo, _branch = release_conn()
    if release_setting("hook_id"):
        try:
            rel.delete_hook(token, repo, release_setting("hook_id"))
        except rel.ReleaseError:
            pass
    for key in ("token", "hook_secret", "hook_id", "repo"):
        put_release_setting(key, "", commit=False)
    db.session.commit()
    _release_memory["builds_at"] = None
    flash("GitHub disconnected. The live site keeps running the build it has.", "success")
    return redirect(url_for("releases_page"))


@app.route("/settings/releases/check", methods=["POST"])
@login_required
def releases_check():
    check_csrf()
    flash(release_check("Checked by %s" % current_user.username), "success")
    return redirect(url_for("releases_page"))


@app.route("/settings/releases/deploy", methods=["POST"])
@login_required
def releases_deploy():
    check_csrf()
    sha = request.form.get("sha", "").strip()
    if not (len(sha) == 40 and all(ch in "0123456789abcdef" for ch in sha)):
        abort(400)
    token, repo, _branch = release_conn()
    try:
        meta = rel.commit(token, repo, sha)
    except rel.ReleaseError as exc:
        flash(str(exc), "error")
        return redirect(url_for("releases_page"))
    builds, _error = release_builds()
    is_newest = bool(builds) and builds[0]["sha"] == sha
    source = "manual" if is_newest else "rollback"
    release, said = start_release(sha, source, current_user.username, meta=meta)
    if release and source == "rollback":
        put_release_setting("auto", "0", commit=False)
        put_release_setting("paused_note", "Paused because %s rolled back to %s on %s." % (
            current_user.username, meta["short"], datetime.utcnow().strftime("%b %d, %Y %H:%M UTC")))
    elif release and is_newest:
        put_release_setting("paused_note", "")
    flash(said, "success" if release else "error")
    return redirect(url_for("releases_page"))


@app.route("/settings/releases/<int:release_id>/restore", methods=["POST"])
@login_required
def releases_restore(release_id):
    check_csrf()
    snapshot = db.get_or_404(Release, release_id)
    if snapshot.source != "snapshot" or not os.path.isfile(snapshot.zip_path):
        flash("That snapshot can no longer be restored.", "error")
        return redirect(url_for("releases_page"))
    release, said = start_release("", "snapshot", current_user.username, zip_path=snapshot.zip_path,
                                  meta={"title": snapshot.title})
    if release:
        put_release_setting("auto", "0", commit=False)
        put_release_setting("paused_note", "Paused because %s restored the pre-GitHub code." % current_user.username)
    flash(said, "success" if release else "error")
    return redirect(url_for("releases_page"))


@app.route("/settings/releases/auto", methods=["POST"])
@login_required
def releases_auto():
    check_csrf()
    turn_on = request.form.get("on") == "1"
    put_release_setting("auto", "1" if turn_on else "0", commit=False)
    put_release_setting("paused_note", "" if turn_on else "Paused by %s." % current_user.username)
    if turn_on:
        flash("Auto-deploy is on. " + release_check("Auto-deploy (switched on by %s)" % current_user.username), "success")
    else:
        flash("Auto-deploy is paused. New builds will wait here until you deploy them.", "success")
    return redirect(url_for("releases_page"))


@app.route("/releases/github-hook", methods=["POST"])
def releases_github_hook():
    """GitHub's ping when the branch changes. Only a correctly signed push to the branch does anything."""
    body = request.get_data(cache=False) or b""
    if not rel.signature_ok(release_secret("hook_secret"), body, request.headers.get("X-Hub-Signature-256", "")):
        return jsonify({"ok": False, "said": "bad signature"}), 403
    event = request.headers.get("X-GitHub-Event", "")
    if event == "ping":
        return jsonify({"ok": True, "said": "pong"})
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except ValueError:
        return jsonify({"ok": False, "said": "not json"}), 400
    _token, _repo, branch = release_conn()
    if event == "workflow_run":          # the tests finished: a build that was waiting for them may go now
        run = payload.get("workflow_run") or {}
        if payload.get("action") != "completed" or run.get("name") != rel.CHECK_NAME or run.get("head_branch") != branch:
            return jsonify({"ok": True, "said": "not the release branch's tests"})
    elif event != "push" or payload.get("ref") != "refs/heads/" + branch:
        return jsonify({"ok": True, "said": "not the release branch"})
    _release_check_in_background("Auto-deploy (GitHub webhook)")
    return jsonify({"ok": True, "said": "checking"}), 202


# Create tables on import — this runs whether the app is started with
# `python app.py` locally or loaded by the WSGI server on PythonAnywhere,
# which never executes the __main__ block below.
with app.app_context():
    def add_column_if_missing(table_name, column_name, sql_definition):
        columns = {row[1] for row in db.session.execute(text(f"PRAGMA table_info({table_name})"))}
        if columns and column_name not in columns:
            db.session.execute(text(f"ALTER TABLE {table_name} ADD COLUMN {column_name} {sql_definition}"))

    existing_service_columns = {row[1] for row in db.session.execute(text("PRAGMA table_info(service)"))}
    if existing_service_columns and "estimated_labor_hours" not in existing_service_columns:
        db.session.execute(text("ALTER TABLE service ADD COLUMN estimated_labor_hours FLOAT NOT NULL DEFAULT 0"))
        db.session.commit()
    existing_training_columns = {row[1] for row in db.session.execute(text("PRAGMA table_info(training)"))}
    if existing_training_columns and "description" not in existing_training_columns:
        db.session.execute(text("ALTER TABLE training ADD COLUMN description TEXT NOT NULL DEFAULT ''"))
        db.session.execute(text("UPDATE training SET description = notes WHERE description = '' AND notes != ''"))
        db.session.execute(text("UPDATE training SET notes = '' WHERE description != ''"))
        db.session.commit()
    for table, column, sql in [
        ("client", "updated_at", "DATETIME"), ("client", "company_name", "VARCHAR(180) NOT NULL DEFAULT ''"),
        ("client", "other_contacts", "TEXT NOT NULL DEFAULT ''"), ("client", "tags", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("client", "lead_source", "VARCHAR(120) NOT NULL DEFAULT ''"), ("client", "jobber_id", "VARCHAR(80) NOT NULL DEFAULT ''"),
        ("client", "jobber_url", "VARCHAR(255) NOT NULL DEFAULT ''"), ("client", "jobber_raw", "TEXT NOT NULL DEFAULT ''"),
        ("client", "jobber_synced_at", "DATETIME"),
        ("job", "source", "VARCHAR(20) NOT NULL DEFAULT ''"), ("job", "jobber_id", "VARCHAR(80) NOT NULL DEFAULT ''"),
        ("job", "jobber_number", "VARCHAR(20) NOT NULL DEFAULT ''"), ("job", "jobber_url", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("job", "jobber_quote_id", "VARCHAR(80) NOT NULL DEFAULT ''"), ("job", "jobber_quote_number", "VARCHAR(20) NOT NULL DEFAULT ''"),
        ("job", "jobber_quote_status", "VARCHAR(40) NOT NULL DEFAULT ''"), ("job", "jobber_quote_total", "FLOAT"),
        ("job", "jobber_request_id", "VARCHAR(80) NOT NULL DEFAULT ''"), ("job", "jobber_raw", "TEXT NOT NULL DEFAULT ''"),
        ("job", "jobber_synced_at", "DATETIME"), ("job", "archived_at", "DATETIME"),
        ("job", "archive_reason", "VARCHAR(400) NOT NULL DEFAULT ''"), ("job", "archived_by_user_id", "INTEGER"),
        ("quote", "pricing_needed_json", "TEXT NOT NULL DEFAULT ''"), ("quote", "sheet_matches_json", "TEXT NOT NULL DEFAULT ''"), ("quote", "web_prices_json", "TEXT NOT NULL DEFAULT ''"), ("price_sync_run", "search_json", "TEXT NOT NULL DEFAULT ''"), ("quote", "labor_suggest_json", "TEXT NOT NULL DEFAULT ''"), ("quote", "scope_json", "TEXT NOT NULL DEFAULT ''"), ("quote", "review_json", "TEXT NOT NULL DEFAULT ''"),
        ("quote", "tax_rate_snapshot", "FLOAT"), ("quote", "observations_json", "TEXT NOT NULL DEFAULT ''"),
        ("price_item", "picture_asked_at", "DATETIME"),
        ("price_item", "lumens", "FLOAT"), ("price_item", "lumens_source", "VARCHAR(20) NOT NULL DEFAULT ''"),
        ("price_item", "specs_json", "TEXT NOT NULL DEFAULT ''"), ("price_item", "product_url", "VARCHAR(400) NOT NULL DEFAULT ''"),
        ("price_item", "specs_at", "DATETIME"), ("quote", "lighting_json", "TEXT NOT NULL DEFAULT ''"), ("quote", "ai_working_since", "DATETIME"), ("quote", "ai_heartbeat", "DATETIME"), ("quote", "ai_run", "VARCHAR(20) NOT NULL DEFAULT ''"), ("quote", "ai_stage", "VARCHAR(200) NOT NULL DEFAULT ''"), ("quote", "kind", "VARCHAR(20) NOT NULL DEFAULT 'residential'"),
        ("quote", "rate_key", "VARCHAR(20) NOT NULL DEFAULT 'standard'"), ("quote", "bid_review_json", "TEXT NOT NULL DEFAULT ''"),
        ("quote_option_service", "source_url", "VARCHAR(400) NOT NULL DEFAULT ''"), ("quote_option_service", "source_note", "VARCHAR(255) NOT NULL DEFAULT ''"),
        ("quote_option_service", "source_price", "FLOAT"), ("quote_option_service", "source_at", "DATETIME"), ("quote_option_service", "source_item_id", "INTEGER"),
        ("job_agreement", "link_note", "VARCHAR(300) NOT NULL DEFAULT ''"), ("quote_option", "lighting_json", "TEXT NOT NULL DEFAULT ''"),
        ("price_item", "image_path", "VARCHAR(255) NOT NULL DEFAULT ''"), ("price_item", "image_source", "VARCHAR(20) NOT NULL DEFAULT ''"),
        ("price_sync_run", "item_ids_json", "TEXT NOT NULL DEFAULT ''"),
        ("price_sync_run", "mode", "VARCHAR(20) NOT NULL DEFAULT ''"),
        ("price_sync_run", "limit_items", "INTEGER NOT NULL DEFAULT 0"),
        ("price_sync_run", "cart_json", "TEXT NOT NULL DEFAULT ''"),
        ("job_material_order", "cart_name", "VARCHAR(120) NOT NULL DEFAULT ''"), ("job_material_order", "cart_batch_id", "INTEGER"), ("job_material_order", "update_batch_id", "INTEGER"),
        ("job_material_order", "cart_status", "VARCHAR(30) NOT NULL DEFAULT ''"), ("job_material_order", "cart_message", "VARCHAR(400) NOT NULL DEFAULT ''"),
        ("job_material_order", "cart_results_json", "TEXT NOT NULL DEFAULT ''"),
    ]:
        add_column_if_missing(table, column, sql)
    add_column_if_missing("user", "role_id", "INTEGER")
    add_column_if_missing("user", "hourly_rate", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("user", "theme", "VARCHAR(10) NOT NULL DEFAULT ''")
    add_column_if_missing("service", "has_steps", "BOOLEAN NOT NULL DEFAULT 0")
    add_column_if_missing("job", "work_start_time", "VARCHAR(5) NOT NULL DEFAULT ''")
    add_column_if_missing("service", "drawing_spots_json", "TEXT NOT NULL DEFAULT ''")
    add_column_if_missing("clock_session", "jobber_id", "VARCHAR(80) NOT NULL DEFAULT ''")
    add_column_if_missing("expense", "jobber_id", "VARCHAR(80) NOT NULL DEFAULT ''")
    add_column_if_missing("job_visit", "hourly_rate", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("job", "job_number", "INTEGER")
    add_column_if_missing("job", "contract_amount", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("job", "material_cost", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("job", "drive_minutes", "FLOAT")
    add_column_if_missing("job", "drive_distance_miles", "FLOAT")
    add_column_if_missing("job", "drive_checked_at", "DATETIME")
    add_column_if_missing("job", "drive_error", "VARCHAR(255) NOT NULL DEFAULT ''")
    add_column_if_missing("job", "drive_minutes_override", "FLOAT")
    add_column_if_missing("job_material_order_item", "ordered_at", "DATE")
    add_column_if_missing("job_material_order_item", "order_ref", "VARCHAR(120) NOT NULL DEFAULT ''")
    add_column_if_missing("job_material_order_item", "eta", "DATE")
    add_column_if_missing("job_material_order_item", "tracking", "VARCHAR(300) NOT NULL DEFAULT ''")
    add_column_if_missing("job_material_order_item", "arrived_at", "DATETIME")
    add_column_if_missing("job_invoice", "due_at", "DATETIME")
    add_column_if_missing("role", "view_sales", "BOOLEAN NOT NULL DEFAULT 1")
    add_column_if_missing("quote_option_service", "price_item_id", "INTEGER")
    add_column_if_missing("quote_option_service", "material_unit_price", "FLOAT")
    add_column_if_missing("quote_option_service", "markup_pct", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("service", "info_json", "TEXT NOT NULL DEFAULT ''")
    add_column_if_missing("service", "client_lines_json", "TEXT NOT NULL DEFAULT ''")          # 1.88.0
    add_column_if_missing("price_item", "client_line", "VARCHAR(300) NOT NULL DEFAULT ''")     # 1.88.0
    add_column_if_missing("quote_option", "client_wording_json", "TEXT NOT NULL DEFAULT ''")   # 1.88.0
    add_column_if_missing("quote_option_service", "labor_hours_per_unit", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("quote_option_service", "labor_rate_snapshot", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("quote_option_service", "manual_priced", "BOOLEAN NOT NULL DEFAULT 0")
    add_column_if_missing("quote_option_service", "manually_edited", "BOOLEAN NOT NULL DEFAULT 0")
    add_column_if_missing("quote_option_service", "labor_typed_hours", "FLOAT")
    add_column_if_missing("quote_option", "manually_edited", "BOOLEAN NOT NULL DEFAULT 0")
    add_column_if_missing("quote_option", "manual_total_override", "FLOAT")
    add_column_if_missing("quote_option", "manual_total_base", "FLOAT")
    add_column_if_missing("price_item", "active", "BOOLEAN NOT NULL DEFAULT 1")
    add_column_if_missing("price_item", "labor_hours_per_unit", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("ai_agent", "prompt", "TEXT NOT NULL DEFAULT ''")
    add_column_if_missing("onsite_inspection", "home_age", "TEXT NOT NULL DEFAULT 'unknown'")
    add_column_if_missing("onsite_inspection", "top_sellers_json", "TEXT NOT NULL DEFAULT '[]'")
    add_column_if_missing("quote", "option_count", "INTEGER NOT NULL DEFAULT 6")
    add_column_if_missing("quote", "ai_snapshot_json", "TEXT NOT NULL DEFAULT ''")
    add_column_if_missing("quote", "travel_minutes_snapshot", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("quote", "travel_cost_snapshot", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("quote", "travel_origin_snapshot", "VARCHAR(255) NOT NULL DEFAULT ''")
    add_column_if_missing("quote", "travel_destination_snapshot", "VARCHAR(255) NOT NULL DEFAULT ''")
    add_column_if_missing("quote", "travel_method_snapshot", "VARCHAR(40) NOT NULL DEFAULT 'estimated'")
    add_column_if_missing("quick_quote", "option_count", "INTEGER NOT NULL DEFAULT 6")
    add_column_if_missing("service_tool", "tool_id", "INTEGER")
    add_column_if_missing("service_tool", "tool_type", "VARCHAR(80) NOT NULL DEFAULT 'Other'")
    add_column_if_missing("service_tool", "rental_cost", "FLOAT NOT NULL DEFAULT 0")
    add_column_if_missing("price_sync_run", "only_zero_prices", "BOOLEAN NOT NULL DEFAULT 0")
    add_column_if_missing("service", "markets", "VARCHAR(20) NOT NULL DEFAULT 'both'")
    add_column_if_missing("service", "option_group_id", "INTEGER")
    add_column_if_missing("service", "option_name", "VARCHAR(60) NOT NULL DEFAULT ''")
    add_column_if_missing("service", "option_sort", "INTEGER NOT NULL DEFAULT 10")
    add_column_if_missing("quote", "exclusions_json", "TEXT NOT NULL DEFAULT ''")
    add_column_if_missing("quote", "proposal_saved_at", "DATETIME")
    add_column_if_missing("quote", "scope_of_work", "TEXT NOT NULL DEFAULT ''")
    add_column_if_missing("quote", "setup_confirmed_at", "DATETIME")
    add_column_if_missing("quote", "from_quote_id", "INTEGER")                                # 1.89.0
    add_column_if_missing("job", "kind", "VARCHAR(20) NOT NULL DEFAULT ''")                    # 1.90.0
    add_column_if_missing("quote", "reviewed_at", "DATETIME")                                 # 1.91.0
    add_column_if_missing("quote", "reviewed_by_user_id", "INTEGER")                          # 1.91.0
    add_column_if_missing("service", "use_calculated_labor", "BOOLEAN NOT NULL DEFAULT 0")
    add_column_if_missing("price_item", "dup_key", "VARCHAR(180)")
    add_column_if_missing("price_item", "part_key", "VARCHAR(100)")
    add_column_if_missing("supplier_part_number", "part_key", "VARCHAR(120)")
    add_column_if_missing("supplier_part_number", "supplier_key", "VARCHAR(100)")
    db.session.commit()
    db.create_all()
    # Quoting looks only at confirmed, priced items: an index keeps those searches quick however big Cooper's catalog gets
    db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_price_item_quoting ON price_item (active, category, price)"))
    # 1.82.0: the duplicate check looks these up instead of reading every item
    db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_price_item_dup_key ON price_item (dup_key)"))
    db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_price_item_part_key ON price_item (part_key)"))
    db.session.execute(text("CREATE INDEX IF NOT EXISTS ix_supplier_part_number_part_key ON supplier_part_number (part_key)"))
    db.session.commit()
    # 1.93.0: the Pricing Sheet page counts, searches and sorts on these alone (a few MB) instead of the items' rows (Cooper's specs, ~1 GB)
    # Made once (it reads the sheet once, maybe a minute on the live sheet); a worker that finds the database busy starts anyway and
    # the next start makes it. The page works without them, only slower.
    for statement in ("CREATE INDEX IF NOT EXISTS ix_price_item_find ON price_item (active, category, name, cooper_part_number, unit, price, labor_hours_per_unit)",
                      "CREATE INDEX IF NOT EXISTS ix_supplier_part_number_find ON supplier_part_number (price_item_id, supplier, part_number)",
                      "CREATE INDEX IF NOT EXISTS ix_supplier_part_number_supplier ON supplier_part_number (supplier, price_item_id)"):
        try:
            db.session.execute(text(statement))
            db.session.commit()
        except Exception:  # noqa: BLE001
            db.session.rollback()
            app.logger.warning("Pricing Sheet index not made yet (the database was busy): %s", statement[27:60])
    fill_sheet_keys()
    # 1.64.0: tier names are no longer reset at every start (the office may rename an option or add one by hand). Once, a draft
    # of 2 to 5 options still on the old names (Platinum on top) takes the new ones; a sent quote keeps what the client saw.
    tier_names_once()
    for service_tool in ServiceTool.query.filter_by(tool_id=None).order_by(ServiceTool.id).all():
        lookup_key = normalize_item_name(service_tool.name)
        catalog_tool = ToolCatalog.query.filter_by(lookup_key=lookup_key).first() if lookup_key else None
        if catalog_tool is None and lookup_key:
            catalog_tool = ToolCatalog(name=service_tool.name, lookup_key=lookup_key, tool_type=service_tool.tool_type or "Other", rental_cost=max(service_tool.rental_cost or 0, 0))
            db.session.add(catalog_tool); db.session.flush()
        if catalog_tool:
            service_tool.tool_id = catalog_tool.id
            service_tool.name = catalog_tool.name
            service_tool.tool_type = catalog_tool.tool_type
            service_tool.rental_cost = catalog_tool.rental_cost
    role_defaults = {
        "Admin": dict(is_admin=True, view_pricing=True, view_all_schedules=True, view_all_timesheets=True, view_finance=True, manage_users=True, manage_agents=True),
        "Office": dict(view_quoting=True, view_pricing=True, view_services=True, view_clients=True, view_jobs=True, view_schedule=True, view_all_schedules=True, view_time=True, view_all_timesheets=True, view_tasks=True, view_training=True, view_finance=True, view_expenses=True, view_sales=True),
        "Foreman": dict(view_quoting=True, view_pricing=False, view_services=True, view_clients=True, view_jobs=True, view_schedule=True, view_all_schedules=True, view_time=True, view_all_timesheets=False, view_tasks=True, view_training=True, view_finance=False, view_expenses=True, view_sales=True),
        "Installer": dict(view_quoting=False, view_pricing=False, view_services=True, view_clients=False, view_jobs=True, view_schedule=True, view_all_schedules=False, view_time=True, view_all_timesheets=False, view_tasks=True, view_training=True, view_finance=False, view_expenses=True, view_sales=True),
    }
    for role_name, defaults in role_defaults.items():
        role = Role.query.filter_by(name=role_name).first()
        if role is None:
            role = Role(name=role_name, **defaults); db.session.add(role)
    db.session.flush()
    two_roles_once()
    maintenance_plans_once()
    maintenance_plans_commercial_once()
    typed_price_base_once()
    admin_role = Role.query.filter_by(name="Admin").first()
    for user in User.query.filter_by(role_id=None).all(): user.role = admin_role
    next_number = 700
    for job in Job.query.filter(Job.job_number.is_(None)).order_by(Job.created_at, Job.id).all():     # 1.86.0: only the ones without a number
        if job.job_number is None:
            while Job.query.filter_by(job_number=next_number).first(): next_number += 1
            job.job_number = next_number; next_number += 1
    if CompanySetting.query.filter_by(key="labor_rate").first() is None:
        db.session.add(CompanySetting(key="labor_rate", value="361.90"))
    if CompanySetting.query.filter_by(key="dispatch_address").first() is None:
        db.session.add(CompanySetting(key="dispatch_address", value=DEFAULT_DISPATCH_ADDRESS))
    if CompanySetting.query.filter_by(key="travel_road_factor").first() is None:
        db.session.add(CompanySetting(key="travel_road_factor", value="1.25"))
    if CompanySetting.query.filter_by(key="travel_average_speed").first() is None:
        db.session.add(CompanySetting(key="travel_average_speed", value="45"))
    estimator_version = CompanySetting.query.filter_by(key="travel_estimator_version").first()
    if estimator_version is None or estimator_version.value != "census-free-v1":
        Job.query.filter(Job.drive_minutes_override.is_(None)).update({"drive_minutes":None, "drive_distance_miles":None, "drive_checked_at":None, "drive_error":""}, synchronize_session=False)
        Quote.query.filter_by(status="draft").update({"travel_minutes_snapshot":0, "travel_cost_snapshot":0, "travel_origin_snapshot":"", "travel_destination_snapshot":"", "travel_method_snapshot":"estimated"}, synchronize_session=False)
        if estimator_version is None:
            estimator_version = CompanySetting(key="travel_estimator_version")
            db.session.add(estimator_version)
        estimator_version.value = "census-free-v1"
    if AiAgent.query.filter(db.func.lower(AiAgent.name) == "caden").first() is None:
        db.session.add(AiAgent(name="Caden", role="Powerhouse Quoting AI Agent", identity="You are a thoughtful Powerhouse Electrical Solutions quoting agent. Value service, safety, honesty, and long-term customer relationships over maximizing the price of a job. Use clear homeowner-friendly language and never pressure a client toward the most expensive option.", prompt=DEFAULT_CADEN_PROMPT))
    if AiAgent.query.filter(db.func.lower(AiAgent.name) == "darwin").first() is None:
        db.session.add(AiAgent(name="Darwin", role="Powerhouse Training AI Agent", identity="You organize training knowledge into clear, accurate, practical lessons. Summarize what was actually documented, preserve important safety details, and answer questions from the training record without inventing facts."))
    if AiAgent.query.filter(db.func.lower(AiAgent.name) == "brendon").first() is None:
        db.session.add(AiAgent(name="Brendon", role="Powerhouse Tasking AI Agent", identity="You turn quick conversations into organized, accurately assigned work. Match existing tasks carefully, ask when a person or task is ambiguous, and report exactly what you created, updated, or completed."))
    if AiAgent.query.filter(db.func.lower(AiAgent.name) == "caleb").first() is None:
        db.session.add(AiAgent(name="Caleb", role="Powerhouse Help AI Agent (Ask Caleb)", identity=CALEB_IDENTITY, prompt=CALEB_PROMPT))
    if AiAgent.query.filter(db.func.lower(AiAgent.name) == "mike").first() is None:
        db.session.add(AiAgent(name="Mike", role="Powerhouse Labor Estimating AI Agent", identity="You are Power House Electrical Solutions' labor-time specialist. Ground estimates in uploaded labor references, existing Pricing Sheet labor, and Service labor. State assumptions clearly, distinguish evidence from inference, and never change central labor values without human preview and approval.", prompt="Use uploaded labor manuals as the primary estimating standard. Match recommendations to exact Pricing Sheet items and their stored unit. Show current versus proposed hours, cite a supporting excerpt, and allow a human to approve every update. For questions, explain access, distance, wall or raceway conditions, crew size, setup, and uncertainty. Never invent precision or alter material pricing."))
    caden_agent = AiAgent.query.filter(db.func.lower(AiAgent.name) == "caden").first()
    if caden_agent and not caden_agent.prompt.strip():
        caden_agent.prompt = DEFAULT_CADEN_PROMPT
    elif caden_agent and "PRICING REPAIR AND LABOR MEMORY:" not in caden_agent.prompt:
        caden_agent.prompt = caden_agent.prompt.rstrip() + "\n\n" + CADEN_LABOR_PROMPT_ADDENDUM
    if caden_agent and "MANUAL QUOTE EDITS:" not in caden_agent.prompt:
        caden_agent.prompt = caden_agent.prompt.rstrip() + "\n\n" + CADEN_MANUAL_EDIT_ADDENDUM
    if caden_agent and "OPTION STRATEGY, INCLUDED LABOR, AND SALES OPPORTUNITIES:" not in caden_agent.prompt:
        caden_agent.prompt = caden_agent.prompt.rstrip() + "\n\n" + CADEN_OPTION_STRATEGY_ADDENDUM
    if caden_agent and "PRICES ONLY FROM THE PRICING SHEET:" not in caden_agent.prompt:
        if CADEN_DIRECT_PRICING_ADDENDUM in caden_agent.prompt:          # the old "use the price typed in the chat" rule: replaced
            caden_agent.prompt = caden_agent.prompt.replace(CADEN_DIRECT_PRICING_ADDENDUM, CADEN_SHEET_ONLY_ADDENDUM)
        else:
            caden_agent.prompt = caden_agent.prompt.rstrip() + "\n\n" + CADEN_SHEET_ONLY_ADDENDUM
    if caden_agent and "CLIENT WORDING (plain language):" not in caden_agent.prompt:
        if CADEN_PRESENTATION_WORDING_V1 in caden_agent.prompt:      # the old block, untouched: replace it
            caden_agent.prompt = caden_agent.prompt.replace(CADEN_PRESENTATION_WORDING_V1, CADEN_CLIENT_WORDING_ADDENDUM)
        else:                                                         # edited by hand, or never added: add the new one
            caden_agent.prompt = caden_agent.prompt.rstrip() + "\n\n" + CADEN_CLIENT_WORDING_ADDENDUM
    if caden_agent:
        caden_agent.prompt = caden_agent.prompt.replace(
            "Always create exactly six tiers in this order: Basic, Bronze, Silver, Gold, Diamond, Platinum.",
            "Create exactly the selected three or six tiers in the order supplied by the application."
        ).replace(
            "A six-option quote uses Basic, Bronze, Silver, Gold, Diamond, Platinum. A three-option quote uses Basic, Gold, Platinum.",
            "A six-option quote uses Economy, Basic, Bronze, Silver, Gold, Platinum. A three-option quote uses Economy, Gold, Platinum."
        ).replace(
            "A three-option quote uses Economy, Gold, Platinum.",
            "A three-option quote uses Economy, Silver, Gold. Platinum is the top tier only with six or more options."
        ).replace("(Economy the least, Platinum the most)", "(the first tier the least, the last tier the most)").replace("still build all six options", "still build every selected option").replace(
            "Create exactly the selected three or six tiers in the order supplied by the application.",
            "Create exactly the number of options the office selected (1 to 10), one for each tier supplied by the application, in that order."
        ).replace(
            "Create exactly the number of options selected in the quote—either three or six—and use only the tier names supplied by the application.",
            "Create exactly the number of options selected in the quote (the office picks 1 to 10) and use only the tier names supplied by the application."
        )
    # Preserve every legacy Cooper number while exposing the new multi-supplier model.
    # 1.86.0: only the items still missing it (the keys say so); every item was read here at every start, which took minutes on the live sheet
    has_cooper_row = db.session.query(SupplierPartNumber.id).filter(SupplierPartNumber.price_item_id == PriceItem.id, SupplierPartNumber.part_key == PriceItem.part_key,
                                                                     SupplierPartNumber.supplier_key.like("%cooper%")).exists()
    for item in PriceItem.query.options(db.defer(PriceItem.specs_json)).filter(PriceItem.cooper_part_number != "", ~has_cooper_row).all():
        legacy_number = (item.cooper_part_number or "").strip()
        if legacy_number and not any("cooper" in canonical_item_name(row.supplier) and canonical_part_number(row.part_number) == canonical_part_number(legacy_number) for row in item.supplier_parts):
            item.supplier_parts.append(SupplierPartNumber(supplier="Cooper Electric", part_number=legacy_number))
    # Drafts created before labor-aware quote lines existed are safe to refresh.
    # Confirmed quote snapshots remain untouched.
    draft_rate = get_labor_rate()
    stale_lines = (QuoteOptionService.query.join(QuoteOption, QuoteOptionService.option_id == QuoteOption.id).join(Quote, QuoteOption.quote_id == Quote.id)
                   .filter(Quote.status == "draft", QuoteOptionService.material_unit_price.is_(None)).all())    # 1.86.0: only those lines, never every draft
    for line in stale_lines:
        if line.material_unit_price is not None:
            continue
        if line.service:
            line.material_unit_price = line.service.material_total
            line.labor_hours_per_unit = line.service.labor_hours
            line.labor_rate_snapshot = draft_rate
            line.unit_price = line.service.example_total
        elif line.price_item:
            line.material_unit_price = line.price_item.price
            line.labor_hours_per_unit = line.price_item.labor_hours_per_unit
            line.labor_rate_snapshot = draft_rate
            line.unit_price = line.price_item.price + (line.price_item.labor_hours_per_unit * draft_rate)
    db.session.commit()
    # One-time, non-destructive bridge for services created before the pricing
    # sheet existed. Existing line items become centralized catalog items.
    changed = False
    for line in ServiceItem.query.filter(~ServiceItem.pricing_link.has()).all():          # 1.86.0: only parts without a Pricing Sheet link
        if line.pricing_link:
            continue
        catalog = PriceItem.query.filter_by(lookup_key=normalize_item_name(line.name), active=True).first()
        if catalog is None:
            catalog = PriceItem(name=line.name, lookup_key=normalize_item_name(line.name), unit=line.unit or "ea", price=line.unit_price or 0)
            db.session.add(catalog)
            db.session.flush()
        line.pricing_link = ServiceItemPricingLink(price_item=catalog)
        changed = True
    if changed:
        db.session.commit()

if __name__ == "__main__":
    app.run(debug=True)
