"""Shared Pydantic models for 58:12 Global Connect CRM"""
from pydantic import BaseModel, ConfigDict
from typing import List, Optional, Dict, Any


class UserRegister(BaseModel):
    name: str
    email: str
    phone: Optional[str] = None
    national_id: Optional[str] = None
    password: str

class UserLogin(BaseModel):
    identifier: str
    password: str
    totp_code: Optional[str] = None
    # Slug or id, for when one email belongs to people in two organisations.
    organization: Optional[str] = None

class UserOut(BaseModel):
    model_config = ConfigDict(extra="ignore")
    id: str
    name: str
    email: str
    phone: Optional[str] = None
    national_id: Optional[str] = None
    role: str = "volunteer"
    status: str = "active"
    created_at: str

class MemberCreate(BaseModel):
    name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    national_id: Optional[str] = None
    role: str = "Staff"
    secondary_roles: Optional[List[str]] = []
    group: Optional[str] = None
    gender: Optional[str] = None
    date_of_birth: Optional[str] = None
    address: Optional[str] = None
    emergency_contact: Optional[str] = None
    notes: Optional[str] = None
    location_id: Optional[str] = None
    location_ids: Optional[List[str]] = []
    department: Optional[str] = None
    departments: Optional[List[str]] = []
    program: Optional[str] = None
    title: Optional[str] = None
    is_parent: bool = False
    is_customer: bool = False
    is_donor: bool = False
    is_resident: bool = False
    resident_location_id: Optional[str] = None
    is_medical: bool = False
    has_restricted_access: bool = False
    pin: Optional[str] = None

class MemberUpdate(BaseModel):
    name: Optional[str] = None
    email: Optional[str] = None
    phone: Optional[str] = None
    national_id: Optional[str] = None
    role: Optional[str] = None
    secondary_roles: Optional[List[str]] = None
    group: Optional[str] = None
    gender: Optional[str] = None
    status: Optional[str] = None
    date_of_birth: Optional[str] = None
    address: Optional[str] = None
    emergency_contact: Optional[str] = None
    notes: Optional[str] = None
    location_id: Optional[str] = None
    location_ids: Optional[List[str]] = None
    department: Optional[str] = None
    departments: Optional[List[str]] = None
    program: Optional[str] = None
    title: Optional[str] = None
    is_parent: Optional[bool] = None
    is_customer: Optional[bool] = None
    is_donor: Optional[bool] = None
    is_medical: Optional[bool] = None
    is_resident: Optional[bool] = None
    has_restricted_access: Optional[bool] = None
    resident_location_id: Optional[str] = None
    pin: Optional[str] = None
    # iter353 — PINs are write-only. Blank `pin` keeps the current one; this
    # flag is the explicit way to remove it.
    clear_pin: Optional[bool] = None

class FamilyCreate(BaseModel):
    family_name: str
    primary_contact_name: str
    primary_contact_email: Optional[str] = None
    primary_contact_phone: Optional[str] = None
    # iter371 — the contact is picked from the directory, so keep the link
    primary_contact_person_id: Optional[str] = None
    primary_contact_person_type: Optional[str] = None
    address: Optional[str] = None
    notes: Optional[str] = None
    parent_ids: Optional[List[str]] = []
    guardians: Optional[List[dict]] = []
    location_id: Optional[str] = None

class ChildCreate(BaseModel):
    name: str
    date_of_birth: Optional[str] = None
    gender: Optional[str] = None
    family_id: Optional[str] = None
    class_group: Optional[str] = None
    grade: Optional[str] = None
    school: Optional[str] = None
    medical_notes: Optional[str] = None
    allergies: Optional[str] = None
    emergency_contact: Optional[str] = None
    notes: Optional[str] = None
    parent_ids: Optional[List[str]] = []
    location_id: Optional[str] = None
    is_resident: Optional[bool] = False
    resident_location_id: Optional[str] = None
    is_sponsored: Optional[bool] = False
    sponsor_first_name: Optional[str] = None
    is_medical: Optional[bool] = False
    photo_url: Optional[str] = None

class GuestCreate(BaseModel):
    name: str
    email: Optional[str] = None
    phone: Optional[str] = None
    visit_date: Optional[str] = None
    referred_by: Optional[str] = None
    address: Optional[str] = None
    notes: Optional[str] = None
    is_parent: Optional[bool] = False
    is_medical: Optional[bool] = False
    is_resident: Optional[bool] = False
    resident_location_id: Optional[str] = None
    family_id: Optional[str] = None
    location_id: Optional[str] = None
    group: Optional[str] = None
    # iter344f — spouse linkage. Set from Family editor (auto-paired when
    # exactly 2 parents are on a family) or manually from the guest profile.
    spouse_id: Optional[str] = None

class EventCreate(BaseModel):
    title: str
    type: str = "meeting"
    date: str
    end_date: Optional[str] = None  # iter 265 — multi-day events (inclusive)
    time: Optional[str] = None
    end_time: Optional[str] = None
    location: Optional[str] = None
    location_id: Optional[str] = None
    venue_id: Optional[str] = None
    capacity: int = 5   # iter383 — small by default; the venue's own capacity wins when one is picked
    description: Optional[str] = None
    is_public: bool = False   # iter 265 — default to private
    is_free: bool = True
    price: Optional[float] = None
    visibility: str = "internal"   # iter 265 — default to internal
    is_recurring: bool = False
    recurrence_pattern: Optional[str] = None
    recurrence_day: Optional[int] = None
    recurrence_interval: Optional[int] = 1
    recurrence_end_date: Optional[str] = None
    recurrence_days_of_week: Optional[List[int]] = []
    recurrence_week_of_month: Optional[int] = None
    programme_id: Optional[str] = None
    country: Optional[str] = None
    ticket_tiers: Optional[List[Dict[str, Any]]] = []
    waitlist_enabled: bool = True
    # Staff invited to a `visibility: "private"` event. Everyone else sees an
    # opaque "Busy" block instead of the details.
    invitee_ids: Optional[List[str]] = []

class EventUpdate(BaseModel):
    title: Optional[str] = None
    type: Optional[str] = None
    date: Optional[str] = None
    end_date: Optional[str] = None  # iter 265 — multi-day
    time: Optional[str] = None
    end_time: Optional[str] = None
    location: Optional[str] = None
    location_id: Optional[str] = None
    venue_id: Optional[str] = None
    capacity: Optional[int] = None
    description: Optional[str] = None
    is_public: Optional[bool] = None
    is_free: Optional[bool] = None
    price: Optional[float] = None
    visibility: Optional[str] = None
    status: Optional[str] = None
    is_recurring: Optional[bool] = None
    recurrence_pattern: Optional[str] = None
    recurrence_day: Optional[int] = None
    country: Optional[str] = None
    ticket_tiers: Optional[List[Dict[str, Any]]] = None
    waitlist_enabled: Optional[bool] = None
    invitee_ids: Optional[List[str]] = None

class TaskCreate(BaseModel):
    title: str
    description: Optional[str] = None
    status: str = "todo"
    priority: str = "medium"
    assignee: Optional[str] = None
    assignees: Optional[List[str]] = []
    due_date: Optional[str] = None
    tags: Optional[List[str]] = []
    labels: Optional[List[dict]] = []
    checklist: Optional[List[dict]] = []
    attachments: Optional[List[dict]] = []
    board_id: Optional[str] = None
    list_id: Optional[str] = None
    list_name: Optional[str] = None
    position: Optional[int] = 0
    is_archived: bool = False
    is_recurring: bool = False
    recurrence_pattern: Optional[str] = None
    recurrence_interval: Optional[int] = 1


class TaskUpdate(BaseModel):
    title: Optional[str] = None
    description: Optional[str] = None
    status: Optional[str] = None
    priority: Optional[str] = None
    assignee: Optional[str] = None
    assignees: Optional[List[str]] = None
    due_date: Optional[str] = None
    tags: Optional[List[str]] = None
    labels: Optional[List[dict]] = None
    checklist: Optional[List[dict]] = None
    attachments: Optional[List[dict]] = None
    board_id: Optional[str] = None
    list_id: Optional[str] = None
    list_name: Optional[str] = None
    position: Optional[int] = None
    is_archived: Optional[bool] = None
    is_recurring: Optional[bool] = None
    recurrence_pattern: Optional[str] = None
    recurrence_interval: Optional[int] = None

class CheckInCreate(BaseModel):
    member_id: Optional[str] = None
    member_name: str
    type: str = "member"
    event_id: Optional[str] = None
    event_name: Optional[str] = None
    method: str = "manual"
    pin: Optional[str] = None
    location_id: Optional[str] = None

class VenueCreate(BaseModel):
    name: str
    capacity: Optional[int] = None
    type: str = "hall"
    description: Optional[str] = None
    hourly_rate: Optional[float] = None
    available: bool = True
    location_id: Optional[str] = None
    is_offsite: bool = False
    is_bookable: bool = True
    is_external: bool = False
    country: Optional[str] = None
    address: Optional[str] = None

class VenueUpdate(BaseModel):
    name: Optional[str] = None
    capacity: Optional[int] = None
    type: Optional[str] = None
    description: Optional[str] = None
    hourly_rate: Optional[float] = None
    available: Optional[bool] = None
    location_id: Optional[str] = None
    is_offsite: Optional[bool] = None
    is_bookable: Optional[bool] = None
    is_external: Optional[bool] = None
    country: Optional[str] = None
    address: Optional[str] = None

class PublicBookingCreate(BaseModel):
    name: str
    email: str
    phone: Optional[str] = None
    event_id: str
    num_tickets: int = 1
    payment_method: Optional[str] = None  # cash, mobile_money_mtn, mobile_money_airtel, venmo, card
    agreed_to_terms: bool = False
    tier_id: Optional[str] = None  # which ticket tier (if event has multi-tier pricing)

class SpaceBookingCreate(BaseModel):
    name: str
    email: str
    phone: Optional[str] = None
    venue_id: str
    booking_date: str
    start_time: str
    end_time: str
    purpose: Optional[str] = None

class AuditLogCreate(BaseModel):
    action: str
    resource: str
    resource_id: Optional[str] = None
    details: Optional[dict] = None
