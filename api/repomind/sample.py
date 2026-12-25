"""A small, self-contained checkout repository and deterministic review fixture."""

from textwrap import dedent

SAMPLE_PROMPT = "为订单结算添加满 200 元减 20 元的优惠规则，退款订单不参与优惠，并补充边界测试。"

SAMPLE_PLAN = [
    "沿结算调用链定位计价入口，核对金额单位和退款状态。",
    "在报价时计算单次满减，保留商品原价与现有退款流程。",
    "补充门槛前一分、恰好达标、超额不叠加和已退款四个用例。",
    "检查补丁与 Python 语法，按配置在隔离容器中运行测试。",
]

SAMPLE_SUMMARY = (
    "在订单报价中加入满 200 元减 20 元的单次优惠，已退款订单不参与。"
    "补充 4 个边界用例，金额仍使用整数分。"
)


def _source(value: str) -> str:
    return dedent(value).strip() + "\n"


SAMPLE_FILES = {
    "README.md": _source(
        """
        # Orbit Shop · 结算服务

        小型 Python 3.12 电商计价库，无第三方运行时依赖。

        - 订单金额统一用整数分，1 元 = 100 分。结算时只计算商品金额和优惠，不含运费。
        - 商品原价来自订单行；报价对象单独记录优惠金额，实付为两者之差。
        - 全额退款以已支付的收据为准，不能按当前的优惠策略重新计算。
        - 退款状态通过 OrderStatus.REFUNDED 表示。

        测试入口：python -m unittest discover -s tests -v
        """
    ),
    "shop/__init__.py": '"""Orbit Shop checkout domain."""\n',
    "shop/orders.py": _source(
        '''
        """不可变的订单快照。"""

        from dataclasses import dataclass
        from enum import StrEnum


        class OrderStatus(StrEnum):
            OPEN = "open"
            PAID = "paid"
            REFUNDED = "refunded"


        @dataclass(frozen=True)
        class Line:
            sku: str
            unit_cents: int
            quantity: int = 1

            def __post_init__(self) -> None:
                if self.unit_cents < 0 or self.quantity < 1:
                    raise ValueError("invalid order line")

            @property
            def total_cents(self) -> int:
                return self.unit_cents * self.quantity


        @dataclass(frozen=True)
        class Order:
            order_id: str
            lines: tuple[Line, ...]
            status: OrderStatus = OrderStatus.OPEN

            @property
            def subtotal_cents(self) -> int:
                return sum(line.total_cents for line in self.lines)
        '''
    ),
    "shop/pricing.py": _source(
        '''
        """订单结算计价：统一使用整数分。"""

        from dataclasses import dataclass

        from shop.orders import Order, OrderStatus


        @dataclass(frozen=True)
        class Quote:
            subtotal_cents: int
            discount_cents: int

            @property
            def total_cents(self) -> int:
                return self.subtotal_cents - self.discount_cents


        def discount_for(subtotal_cents: int, status: OrderStatus) -> int:
            """返回整单优惠额，单位为分。"""
            return 0


        def quote(order: Order) -> Quote:
            subtotal = order.subtotal_cents
            return Quote(subtotal, discount_for(subtotal, order.status))
        '''
    ),
    "shop/checkout.py": _source(
        '''
        """生成结算收据，已关闭的订单不可重复结算。"""

        from shop.orders import Order, OrderStatus
        from shop.pricing import quote
        from shop.receipts import Receipt


        def checkout(order: Order) -> Receipt:
            if order.status != OrderStatus.OPEN or not order.lines:
                raise ValueError("order is not payable")
            price = quote(order)
            return Receipt(order.order_id, price.total_cents)
        '''
    ),
    "shop/receipts.py": _source(
        '''
        """实付金额快照，不受后续规则变更影响。"""

        from dataclasses import dataclass


        @dataclass(frozen=True)
        class Receipt:
            order_id: str
            paid_cents: int
        '''
    ),
    "shop/refunds.py": _source(
        '''
        """退款金额取实际付款收据，不重新计价。"""

        from shop.orders import Order, OrderStatus
        from shop.receipts import Receipt


        def refund_amount(order: Order, receipt: Receipt) -> int:
            if order.status != OrderStatus.PAID:
                raise ValueError("order is not refundable")
            if order.order_id != receipt.order_id:
                raise ValueError("receipt mismatch")
            return receipt.paid_cents
        '''
    ),
    "tests/__init__.py": '"""Orbit Shop regression tests."""\n',
    "tests/test_checkout.py": _source(
        """
        import unittest

        from shop.checkout import checkout
        from shop.orders import Line, Order, OrderStatus
        from shop.pricing import quote


        def basket(amount: int, status: OrderStatus = OrderStatus.OPEN) -> Order:
            return Order("A-11", (Line("pen", amount),), status)


        class CheckoutTests(unittest.TestCase):
            def test_receipt_records_total(self):
                receipt = checkout(basket(3_900))
                self.assertEqual(receipt.paid_cents, 3_900)

            def test_quantities(self):
                order = Order("A-12", (Line("pen", 350, 2), Line("ink", 500)))
                self.assertEqual(quote(order).subtotal_cents, 1_200)

            def test_empty_order(self):
                with self.assertRaises(ValueError):
                    checkout(Order("A-13", ()))

            def test_already_paid(self):
                with self.assertRaises(ValueError):
                    checkout(basket(100, OrderStatus.PAID))

            def test_negative_price(self):
                with self.assertRaises(ValueError):
                    Line("ink", -1)
        """
    ),
    "tests/test_refunds.py": _source(
        """
        import unittest

        from shop.orders import Line, Order, OrderStatus
        from shop.receipts import Receipt
        from shop.refunds import refund_amount


        class RefundTests(unittest.TestCase):
            def setUp(self):
                self.lines = (Line("bag", 25_000),)
                self.order = Order("R-01", self.lines, OrderStatus.PAID)

            def test_only_refund_paid_amount(self):
                amount = refund_amount(self.order, Receipt("R-01", 23_000))
                self.assertEqual(amount, 23_000)

            def test_wrong_receipt(self):
                with self.assertRaises(ValueError):
                    refund_amount(self.order, Receipt("R-02", 23_000))

            def test_no_second_refund(self):
                order = Order("R-01", self.lines, OrderStatus.REFUNDED)
                with self.assertRaises(ValueError):
                    refund_amount(order, Receipt("R-01", 23_000))
        """
    ),
}

_PRICING_HEADER = "from shop.orders import Order, OrderStatus"
_TEST_CLASS = "class CheckoutTests(unittest.TestCase):"
SAMPLE_EDITS = [
    {
        "path": "shop/pricing.py",
        "before": _PRICING_HEADER,
        "after": _PRICING_HEADER + "\n\nTHRESHOLD_CENTS = 20_000\nDISCOUNT_CENTS = 2_000",
    },
    {
        "path": "shop/pricing.py",
        "before": '    """返回整单优惠额，单位为分。"""\n    return 0',
        "after": '''    """满 200 元减 20 元，每单至多一次；退款订单不参与。"""
    if status == OrderStatus.REFUNDED or subtotal_cents < THRESHOLD_CENTS:
        return 0
    return DISCOUNT_CENTS''',
    },
    {
        "path": "tests/test_checkout.py",
        "before": _TEST_CLASS,
        "after": _TEST_CLASS
        + """
    def test_one_cent_below_threshold(self):
        self.assertEqual(checkout(basket(19_999)).paid_cents, 19_999)

    def test_exact_threshold(self):
        self.assertEqual(checkout(basket(20_000)).paid_cents, 18_000)

    def test_discount_applies_only_once(self):
        self.assertEqual(quote(basket(40_000)).discount_cents, 2_000)

    def test_refunded_order_has_no_discount(self):
        order = basket(25_000, OrderStatus.REFUNDED)
        self.assertEqual(quote(order).discount_cents, 0)
""",
    },
]


# Fixed non-production task for explicit, isolated remote acceptance. Use amounts
# different from the built-in demo; a replay of SAMPLE_EDITS must fail the oracle.
LIVE_PROMPT = (
    "For Orbit Shop, change only discount_for in shop/pricing.py and add four new unittest "
    "methods to CheckoutTests in tests/test_checkout.py. A REFUNDED order always gets zero "
    "discount, even for large amounts. For other orders, grant a single discount of 1230 cents "
    "if the subtotal is at least 17550 cents, otherwise zero. Never stack the discount. "
    "Keep existing tests unchanged. Check discount_cents on quote(basket(...)) for amounts "
    "17549, 17550, 35100 and a refunded order above the threshold. Use OrderStatus.REFUNDED "
    "for the last case. Do NOT call checkout in the new tests: it rejects refunded orders."
)
