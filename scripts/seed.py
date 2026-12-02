"""Seed demo data: the three branches (docs/08 coordinates), zones, staff accounts,
riders and a starter menu built from the live mezaandsalt.com categories.

Idempotent — safe to run twice.

Prices are PLACEHOLDERS taken from typical Kampala pricing; the real figures live
on the printed menu (mezaandsalt.com publishes it as images). Owner must confirm
before launch — the schema, not this file, is the source of truth.

Run:  .venv/Scripts/python -m scripts.seed
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import select

from app.db import create_all, session_scope
from app.models import (
    HeroSlide,
    Branch,
    BranchProductAvailability,
    Category,
    DeliveryZone,
    LoyaltyAccount,
    Option,
    OptionGroup,
    Product,
    RiderProfile,
    User,
)
from app.security import Role, hash_password

# Branch names, wards and phone numbers are the ones published on mezaandsalt.com.
BRANCHES = [
    dict(code="kisementi", name="Meza & Salt Kisimenti",
         address="Opp. Acacia Mall, Kisimenti, Kampala",
         phone="0775440264", latitude=0.3376, longitude=32.5875,
         coordinate_source="approximate_osm_anchor"),
    dict(code="ktl-kyanja", name="Meza & Salt KTL Mall, Kyanja",
         address="KTL Mall, Kyanja, Kampala",
         phone="0741739696", latitude=0.3920, longitude=32.6015,
         coordinate_source="approximate_osm_anchor"),
    dict(code="palm-village", name="Meza & Salt Palm Village Mall",
         address="Palm Village Mall, Opp. KIU, Kansanga, Kampala",
         phone="0755756789", latitude=0.2942, longitude=32.6051,
         coordinate_source="approximate_osm_anchor"),
]

# (category, [(name, description, price_ugx, option_group|None)])
MENU = [
    ("Shawarma", [
        ("Chicken Shawarma", "Marinated chicken, salad, house sauce, in flatbread", 12000, "Extras"),
        ("Beef Shawarma", "Spiced beef strips, onions, chilli sauce", 13000, "Extras"),
        ("Mixed Shawarma", "Chicken and beef, loaded", 15000, "Extras"),
        ("Shawarma Platter", "Shawarma meat with chips, salad and sauces", 22000, "Extras"),
    ]),
    ("BBQ Corner", [
        ("BBQ Chicken (Quarter)", "Charcoal-grilled, served with chips", 18000, "Sides"),
        ("BBQ Chicken (Half)", "Charcoal-grilled half chicken", 32000, "Sides"),
        ("Chicken Wings (6)", "Sticky BBQ wings", 16000, "Sides"),
        ("Grilled Goat Ribs", "Slow grilled, chilli salt", 25000, "Sides"),
    ]),
    ("Burgers", [
        ("Chicken Burger", "Grilled chicken fillet, cheese, lettuce", 15000, "Sides"),
        ("Beef Burger", "Beef patty, cheese, pickles", 16000, "Sides"),
        ("Double Beef Burger", "Two patties, double cheese", 24000, "Sides"),
    ]),
    ("Pizza", [
        ("Margherita (Medium)", "Tomato, mozzarella, basil", 22000, None),
        ("Chicken Tikka (Medium)", "Tandoori chicken, peppers, onion", 28000, None),
        ("BBQ Chicken (Large)", "BBQ base, chicken, sweetcorn", 36000, None),
    ]),
    ("Meals", [
        ("Beef Pilau", "Spiced rice with beef stew", 12000, "Sides"),
        ("Chicken Biryani", "Layered spiced rice with chicken", 16000, "Sides"),
        ("Kiddie Meal", "Mini burger, chips and juice", 12000, None),
    ]),
    ("Drinks", [
        ("Fresh Juice", "Passion, mango or orange", 5000, None),
        ("Soda (300ml)", "Chilled bottle", 2500, None),
        ("Water (500ml)", "Still mineral water", 1500, None),
    ]),
]

OPTION_GROUPS = {
    "Sides": [("Chips", 3000), ("Extra Chips", 5000), ("Salad", 2000), ("Groundnuts", 2000)],
    "Extras": [("Extra Cheese", 2000), ("Extra Chicken", 5000), ("Hot Sauce", 1000)],
}

ACCOUNTS = [
    dict(email="owner@meza.test", full_name="Owner", role=Role.OWNER, branch_id=None),
    dict(email="manager@kisementi.test", full_name="Kisimenti Manager",
         role=Role.BRANCH_MANAGER, branch_id=1),
    dict(email="staff@kisementi.test", full_name="Kisimenti Cashier",
         role=Role.BRANCH_STAFF, branch_id=1),
    dict(email="rider@meza.test", full_name="Demo Rider", role=Role.RIDER, branch_id=None),
    dict(email="rider.kyanja@meza.test", full_name="Kyanja Rider", role=Role.RIDER,
         branch_id=None),
    dict(email="cust@meza.test", full_name="Demo Customer", role=Role.CUSTOMER, branch_id=None),
]

# rider email -> branch code they work for (dispatch only offers them that branch)
RIDER_BRANCHES = {
    "rider@meza.test": "kisementi",
    "rider.kyanja@meza.test": "ktl-kyanja",
}


HERO_SLIDES = [
    ("Chicken Shawarma", "Bestseller", "Charcoal-grilled, wrapped to order — the one everybody reorders."),
    ("BBQ Chicken (Half)", "Weekend favourite", "Half a bird, flame-grilled and brushed with our house BBQ glaze."),
    ("Beef Pilau", "Lunch rush", "Spiced rice cooked in beef stock, ready before your meeting starts."),
    ("Mixed Shawarma", "Feed two", "Chicken and beef in one wrap, with chips tucked inside."),
    ("Margherita (Medium)", "Fresh out", "Stone-baked, ragged edges, real mozzarella — 20 minutes from order."),
    ("Kiddie Meal", "For the little ones", "Small portion, big grin. Comes with a juice and no drama."),
]


def main() -> None:
    create_all()
    with session_scope() as db:
        branches: dict[str, Branch] = {}
        for spec in BRANCHES:
            b = db.scalar(select(Branch).where(Branch.code == spec["code"]))
            if b is None:
                b = Branch(**spec, is_active=True)
                db.add(b)
                db.flush()
            else:
                b.phone = spec["phone"]
                b.address = spec["address"]
            branches[spec["code"]] = b
            if not db.scalar(select(DeliveryZone).where(DeliveryZone.branch_id == b.id)):
                db.add(DeliveryZone(branch_id=b.id, name="Kampala central", fee_ugx=3000,
                                    min_order_ugx=10000))

        for b in branches.values():
            if db.scalar(select(Category).where(Category.branch_id == b.id)):
                continue
            for cat_pos, (cat_name, items) in enumerate(MENU):
                cat = Category(branch_id=b.id, name=cat_name, position=cat_pos)
                db.add(cat)
                db.flush()
                for i, (name, desc, price, group_name) in enumerate(items):
                    p = Product(branch_id=b.id, category_id=cat.id, name=name,
                                description=desc, price_ugx=price, position=i)
                    db.add(p)
                    db.flush()
                    db.add(BranchProductAvailability(branch_id=b.id, product_id=p.id,
                                                     state="available"))
                    if group_name:
                        grp = OptionGroup(product_id=p.id, name=group_name,
                                          required=False, max_select=3, position=0)
                        db.add(grp)
                        db.flush()
                        db.add_all([
                            Option(group_id=grp.id, name=oname, price_delta_ugx=delta,
                                   position=j)
                            for j, (oname, delta) in enumerate(OPTION_GROUPS[group_name])
                        ])

        for spec in ACCOUNTS:
            if db.scalar(select(User).where(User.email == spec["email"])):
                continue
            db.add(User(**spec, password_hash=hash_password("Password1!"),
                        phone=None, is_active=True))
        db.flush()

        cust = db.scalar(select(User).where(User.email == "cust@meza.test"))
        if cust and not db.scalar(select(LoyaltyAccount).where(LoyaltyAccount.user_id == cust.id)):
            db.add(LoyaltyAccount(user_id=cust.id, points=0))

        for email, code in RIDER_BRANCHES.items():
            rider = db.scalar(select(User).where(User.email == email))
            if rider is None:
                continue
            profile = db.scalar(select(RiderProfile).where(RiderProfile.user_id == rider.id))
            if profile is None:
                profile = RiderProfile(user_id=rider.id, approval_status="approved",
                                       is_on_duty=True)
                db.add(profile)
            profile.current_branch_id = branches[code].id

        # storefront carousel: real products, so the price on a slide is the price
        if not db.scalar(select(HeroSlide)):
            kis = branches.get("kisementi") or next(iter(branches.values()), None)
            for i, (name, badge, blurb) in enumerate(HERO_SLIDES):
                prod = db.scalar(
                    select(Product).where(Product.branch_id == kis.id, Product.name == name)
                ) if kis else None
                db.add(HeroSlide(
                    branch_id=None, title=name, badge=badge, blurb=blurb,
                    product_id=prod.id if prod else None, sort=i, is_active=True,
                ))

    print("Seed complete: 3 branches, menu, demo accounts (password: Password1!).")
    print("  owner@meza.test | manager@kisementi.test | staff@kisementi.test "
          "| cust@meza.test")
    print("  rider@meza.test (Kisimenti) | rider.kyanja@meza.test (Kyanja)")


if __name__ == "__main__":
    main()
