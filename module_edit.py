"""Edit pages for the planning sections that share one simple shape.

Each section below is a flat row with an "add" form. Its edit page uses the
same template, filled in, and one handler that reads the form according to the
model's own column types. Adding a section means adding an entry to SECTIONS
and an Edit link to its page.

Only the fields named in an entry can be changed, so a crafted form can never
reach wedding_id, tokens or the done/packed/sent flags, which have their own
buttons.
"""

import math
from collections import namedtuple
from datetime import datetime

from flask import flash, redirect, render_template, request, url_for
from sqlalchemy import Boolean, Date, Float, Integer, String, Text, Time

from models import (
    Accommodation, ContingencyPlan, DayOfContact, FloralItem, Gift, HairMakeup,
    Invitation, PackingListItem, PhotoShot, SignageItem, Song, SpeechToast,
    TipItem, VendorQuote, WeddingFavor, db,
)
from security import validate_external_url

# segment:  the URL part after /wedding/<id>/
# endpoint: name of the edit route
# id_arg:   name of the row id in the URL, matching the section's other routes
# view:     endpoint of the page to return to
# noun:     used in messages and the activity log
# blanks:   value stored when a number is left empty, where the add form does
#           the same; other numbers become empty
Section = namedtuple('Section', 'segment endpoint id_arg model template view noun fields urls blanks')


def _section(segment, endpoint, id_arg, model, template, view, noun, fields, urls=(), blanks=None):
    return Section(segment, endpoint, id_arg, model, template, view, noun,
                   tuple(fields.split()), frozenset(urls), blanks or {})


SECTIONS = (
    _section('photos', 'photos_edit', 'shot_id', PhotoShot, 'photos/add.html', 'photos_view', 'photo shot',
             'category description people priority notes'),
    _section('music', 'music_edit', 'song_id', Song, 'music/add.html', 'music_view', 'song',
             'title artist moment duration_minutes spotify_url notes', urls=('spotify_url',)),
    _section('flowers', 'flowers_edit', 'item_id', FloralItem, 'flowers/add.html', 'flowers_view', 'floral item',
             'item_type recipient flowers colors quantity cost notes', blanks={'quantity': 1}),
    _section('invitations', 'invitations_edit', 'item_id', Invitation, 'invitations/add.html', 'invitations_view',
             'stationery item', 'item_type designer quantity cost send_by_date status notes'),
    _section('accommodations', 'accommodations_edit', 'item_id', Accommodation, 'accommodations/add.html',
             'accommodations_view', 'accommodation',
             'accommodation_type name address phone website block_code rate rooms_reserved deadline '
             'welcome_bag welcome_bag_items notes', urls=('website',)),
    _section('hair-makeup', 'hair_makeup_edit', 'appt_id', HairMakeup, 'hair_makeup/add.html', 'hair_makeup_view',
             'appointment', 'person_name service_type appointment_time stylist_name style_notes trial_date cost notes'),
    _section('contingency', 'contingency_edit', 'plan_id', ContingencyPlan, 'contingency/add.html',
             'contingency_view', 'contingency plan', 'category title description contact_name contact_phone notes'),
    _section('tips', 'tips_edit', 'tip_id', TipItem, 'tips/add.html', 'tips_view', 'tip',
             'recipient service_category suggested_amount actual_amount payment_method notes'),
    _section('gifts', 'gifts_edit', 'gift_id', Gift, 'gifts/add.html', 'gifts_view', 'gift',
             'event from_name description estimated_value date_received notes'),
    _section('speeches', 'speeches_edit', 'speech_id', SpeechToast, 'speeches/add.html', 'speeches_view', 'speech',
             'speaker_name speech_type order duration_minutes notes', blanks={'order': 0}),
    _section('favors', 'favors_edit', 'favor_id', WeddingFavor, 'favors/add.html', 'favors_view', 'favor',
             'description quantity cost_per_item vendor assembly_notes order_date notes',
             blanks={'quantity': 0, 'cost_per_item': 0}),
    _section('signage', 'signage_edit', 'item_id', SignageItem, 'signage/add.html', 'signage_view', 'sign',
             'name category description location size material vendor cost status notes'),
    _section('packing-list', 'packing_list_edit', 'item_id', PackingListItem, 'packing_list/add.html',
             'packing_list_view', 'packing list item', 'item_name category assigned_to notes'),
    _section('day-of-contacts', 'day_of_contacts_edit', 'contact_id', DayOfContact,
             'day_of_contacts/add_contact.html', 'day_of_contacts_view', 'contact',
             'name role category phone email arrival_time departure_time setup_location notes'),
    _section('vendor-quotes', 'vendor_quote_edit', 'quote_id', VendorQuote, 'vendors/quote_add.html',
             'vendor_quotes_view', 'vendor quote',
             'category vendor_name contact_info quote_amount package_details pros cons date_received notes'),
)

# Largest whole number every supported database can store in an Integer column.
_MAX_INTEGER = 2**31 - 1


def _label(field):
    return field.replace('_', ' ').capitalize()


def form_value(value):
    """A stored value as the text its form control expects."""
    if value is None:
        return ''
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if hasattr(value, 'hour') and not hasattr(value, 'year'):
        return value.strftime('%H:%M')
    if hasattr(value, 'isoformat'):
        return value.isoformat()
    return str(value)


def _parse_number(raw, whole):
    number = float(raw)
    if not math.isfinite(number) or number < 0:
        raise ValueError
    if whole:
        if not number.is_integer() or number > _MAX_INTEGER:
            raise ValueError
        return int(number)
    return number


def _parse_field(section, column, raw, current):
    """Convert one submitted value. Raises ValueError with a message to show."""
    name, kind = column.name, column.type

    if not raw:
        if not column.nullable:
            raise ValueError(f'{_label(name)} is required.')
        if name in section.blanks:
            return section.blanks[name]
        # Text the user never filled in stays as it was: None or ''.
        return '' if isinstance(kind, String) and current is not None else None

    try:
        if isinstance(kind, (Integer, Float)):
            return _parse_number(raw, whole=isinstance(kind, Integer))
        if isinstance(kind, Date):
            return datetime.strptime(raw, '%Y-%m-%d').date()
        if isinstance(kind, Time):
            return datetime.strptime(raw[:5], '%H:%M').time()
    except ValueError:
        raise ValueError(f"{_label(name)} isn't valid.") from None

    # An address that was already stored must not block edits to other fields.
    if name in section.urls and raw != current:
        validate_external_url(raw)
    if not isinstance(kind, Text) and kind.length and len(raw) > kind.length:
        raise ValueError(f'{_label(name)} can be at most {kind.length} characters.')
    return raw


def parse_section_form(section, item, form):
    """Return (values, errors) for the submitted form; nothing is saved here."""
    values, errors = {}, []
    columns = section.model.__table__.columns
    for name in section.fields:
        column = columns[name]
        if isinstance(column.type, Boolean):
            values[name] = name in form  # an unticked box is not submitted
            continue
        if name not in form:
            continue  # not on the submitted form, so leave it alone
        try:
            values[name] = _parse_field(section, column, form[name].strip(), getattr(item, name))
        except ValueError as exc:
            errors.append(str(exc))
    return values, errors


def register_module_edit_routes(app, login_required, get_wedding, get_entity, log_activity):
    """Add /wedding/<id>/<section>/<row id>/edit for every entry in SECTIONS.

    The helpers are passed in because app.py defines them; importing app here
    would load it twice under `python app.py`.
    """
    for section in SECTIONS:
        app.add_url_rule(
            f'/wedding/<int:wedding_id>/{section.segment}/<int:{section.id_arg}>/edit',
            endpoint=section.endpoint,
            view_func=login_required(_edit_view(section, get_wedding, get_entity, log_activity)),
            methods=['GET', 'POST'],
        )


def _edit_view(section, get_wedding, get_entity, log_activity):
    def edit(wedding_id, **row):
        wedding = get_wedding(wedding_id)
        item = get_entity(section.model, row[section.id_arg], wedding_id)
        status = 200

        if request.method == 'POST':
            values, errors = parse_section_form(section, item, request.form)
            if not errors:
                for name, value in values.items():
                    setattr(item, name, value)
                if section.model is WeddingFavor:
                    item.total_cost = (item.quantity or 0) * (item.cost_per_item or 0)
                log_activity(wedding_id, 'updated', section.noun)
                db.session.commit()
                flash(f'{section.noun.capitalize()} updated!', 'success')
                return redirect(url_for(section.view, wedding_id=wedding_id))
            for error in errors:
                flash(error, 'error')
            shown = {name: request.form.get(name, '') for name in section.fields}
            status = 400
        else:
            shown = {name: form_value(getattr(item, name)) for name in section.fields}
            for name in section.fields:
                if isinstance(section.model.__table__.columns[name].type, Boolean):
                    shown[name] = 'on' if getattr(item, name) else ''

        return render_template(section.template, wedding=wedding, item=item, values=shown), status

    edit.__name__ = section.endpoint
    edit.__doc__ = f'Edit one {section.noun}.'
    return edit
