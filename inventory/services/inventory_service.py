from model.inventory import Stock, StockSet
from repositories.inventory_repository import InventoryRepository


class InventoryService:
    def __init__(self, repository: InventoryRepository):
        self.repository = repository

    def set_stock(self, request: StockSet) -> Stock:
        return self.repository.set_stock(request.event_id, request.total_tickets)

    def get_stock(self, event_id: int) -> Stock | None:
        return self.repository.get_stock(event_id)
