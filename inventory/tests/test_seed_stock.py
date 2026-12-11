import unittest

from seeds.seed_stock import seed


CATALOG = "http://catalog"
INVENTORY = "http://inventory"


class FakeServices:
    def __init__(self, events, stock=None):
        self.events = events
        self.stock = dict(stock or {})
        self.posts = []

    def __call__(self, method, url, body=None):
        if url == f"{CATALOG}/events":
            return 200, self.events
        if method == "POST" and url == f"{INVENTORY}/inventory/stock":
            self.posts.append(body)
            self.stock[body["event_id"]] = body["total_tickets"]
            return 200, body
        event_id = int(url.rsplit("/", 1)[1])
        return (200, {}) if event_id in self.stock else (404, {})


EVENTS = [{"id": 1, "total_tickets": 500}, {"id": 2, "total_tickets": 300}]


class SeedStockTests(unittest.TestCase):
    def test_loads_every_catalog_event(self):
        services = FakeServices(EVENTS)
        self.assertEqual(seed(CATALOG, INVENTORY, request=services), 2)
        self.assertEqual(services.stock, {1: 500, 2: 300})

    def test_running_again_keeps_existing_stock(self):
        services = FakeServices(EVENTS, stock={1: 7})
        self.assertEqual(seed(CATALOG, INVENTORY, request=services), 1)
        self.assertEqual(services.stock, {1: 7, 2: 300})

    def test_test_event_is_reset_even_if_it_exists(self):
        services = FakeServices(EVENTS, stock={1: 0, 2: 300})
        seed(CATALOG, INVENTORY, test_event_id=1, request=services)
        self.assertEqual(services.posts, [{"event_id": 1, "total_tickets": 20}])

    def test_minimum_applies_only_to_new_regular_events(self):
        events = EVENTS + [{"id": 3, "total_tickets": 900}, {"id": 4, "total_tickets": 50}]
        services = FakeServices(events, stock={1: 7})
        seed(CATALOG, INVENTORY, test_event_id=4, request=services, min_tickets=800)
        self.assertEqual(services.stock, {1: 7, 2: 800, 3: 900, 4: 20})

    def test_test_event_ticket_count_can_be_changed(self):
        services = FakeServices(EVENTS)
        seed(CATALOG, INVENTORY, test_event_id=2, test_tickets=5, request=services)
        self.assertEqual(services.stock, {1: 500, 2: 5})

    def test_unexpected_status_stops_the_seed(self):
        def broken(method, url, body=None):
            return (200, EVENTS) if url.startswith(CATALOG) else (503, {})

        with self.assertRaises(RuntimeError):
            seed(CATALOG, INVENTORY, request=broken)


if __name__ == "__main__":
    unittest.main()
