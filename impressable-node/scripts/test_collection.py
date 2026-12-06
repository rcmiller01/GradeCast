"""Test collection service."""
import sys
sys.path.insert(0, '.')

from app.services.collection_service import get_collection_service
from app.models.collection_models import CollectionState, AcquisitionSource

svc = get_collection_service()

# Add a comic
item = svc.add_item(
    title='The Amazing Spider-Man',
    issue_number='300',
    publisher='Marvel',
    year=1988,
    gcd_issue_id=12345,
    state=CollectionState.OWNED
)
print(f'Added: {item.display_name} (ID: {item.id})')

# Update owned details
svc.update_owned_details(item.id, acquisition_cost=25.00, location='Box 1')

# Get item with details
full_item = svc.get_item_with_details(item.id)
print(f'Owned details: {full_item["owned_details"]}')

# Get stats
stats = svc.get_stats()
print(f'Stats: {stats.owned_count} owned, {stats.wishlist_count} wishlist')
print(f'Total cost: ${stats.total_acquisition_cost}')

# Add a wishlist item
wishlist_item = svc.add_item(
    title='Incredible Hulk',
    issue_number='181',
    publisher='Marvel',
    year=1974,
    state=CollectionState.WISHLIST
)
print(f'Added to wishlist: {wishlist_item.display_name}')

# Update stats
stats = svc.get_stats()
print(f'Updated stats: {stats.owned_count} owned, {stats.wishlist_count} wishlist')

print('\\nCollection service test passed!')
