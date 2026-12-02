"""Inventory & Recipe services: automatic stock deduction, low stock alerts, and recipe resolution."""
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.misc import InventoryItem, InventoryMovement, RecipeIngredient
from app.models.orders import Order, OrderItem
from app.services.bus import bus


def deduct_inventory_for_order(db: Session, order: Order) -> None:
    """Deduct stock for items and options in the given order based on configured recipes.

    Idempotent: checks if deductions for this order were already recorded.
    """
    existing = db.scalar(
        select(InventoryMovement.id).where(
            InventoryMovement.reference == f"Order {order.order_number}",
            InventoryMovement.reason == "sale",
        ).limit(1)
    )
    if existing:
        return

    order_items = db.execute(
        select(OrderItem).where(OrderItem.order_id == order.id)
    ).scalars().all()

    for item in order_items:
        # Product recipes
        product_recipes = db.execute(
            select(RecipeIngredient).where(
                RecipeIngredient.branch_id == order.branch_id,
                RecipeIngredient.product_id == item.product_id,
            )
        ).scalars().all()

        for r in product_recipes:
            inv_item = db.scalar(
                select(InventoryItem).where(
                    InventoryItem.id == r.item_id,
                    InventoryItem.branch_id == order.branch_id,
                )
            )
            if inv_item:
                deduction = round(r.quantity_required * item.quantity, 3)
                inv_item.quantity = round(inv_item.quantity - deduction, 3)
                db.add(
                    InventoryMovement(
                        item_id=inv_item.id,
                        delta=-deduction,
                        reason="sale",
                        reference=f"Order {order.order_number}",
                    )
                )
                if inv_item.quantity <= inv_item.reorder_level:
                    bus.publish(
                        f"branch:{order.branch_id}",
                        "inventory_low_stock",
                        {
                            "branch_id": order.branch_id,
                            "item_id": inv_item.id,
                            "item_name": inv_item.name,
                            "quantity": inv_item.quantity,
                            "unit": inv_item.unit,
                            "reorder_level": inv_item.reorder_level,
                        },
                    )

        # Option recipes
        for opt in (item.options_snapshot or []):
            option_id = opt.get("option_id") if isinstance(opt, dict) else None
            if not option_id:
                continue
            option_recipes = db.execute(
                select(RecipeIngredient).where(
                    RecipeIngredient.branch_id == order.branch_id,
                    RecipeIngredient.option_id == option_id,
                )
            ).scalars().all()

            for r in option_recipes:
                inv_item = db.scalar(
                    select(InventoryItem).where(
                        InventoryItem.id == r.item_id,
                        InventoryItem.branch_id == order.branch_id,
                    )
                )
                if inv_item:
                    deduction = round(r.quantity_required * item.quantity, 3)
                    inv_item.quantity = round(inv_item.quantity - deduction, 3)
                    db.add(
                        InventoryMovement(
                            item_id=inv_item.id,
                            delta=-deduction,
                            reason="sale",
                            reference=f"Order {order.order_number}",
                        )
                    )
                    if inv_item.quantity <= inv_item.reorder_level:
                        bus.publish(
                            f"branch:{order.branch_id}",
                            "inventory_low_stock",
                            {
                                "branch_id": order.branch_id,
                                "item_id": inv_item.id,
                                "item_name": inv_item.name,
                                "quantity": inv_item.quantity,
                                "unit": inv_item.unit,
                                "reorder_level": inv_item.reorder_level,
                            },
                        )
