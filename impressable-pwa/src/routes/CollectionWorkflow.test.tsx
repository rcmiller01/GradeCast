import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { CollectionInventoryPage } from './CollectionInventoryPage';
import { addToInventory, listInventory } from '../storage/collectionWorkflowDB';
import type { CollectionItem } from '../types/collection';
import { getAllCollectionItems } from '../storage/collectionDB';
import { authFetchJson } from '../api/apiClient';
const identity=vi.hoisted(()=>({user:{userId:'workflow-ui'}}));
vi.mock('../contexts/AuthContext',()=>({useAuth:()=>identity}));
vi.mock('../storage/collectionDB',()=>({getAllCollectionItems:vi.fn(async()=>[])}));
vi.mock('../api/apiClient',()=>({authFetchJson:vi.fn()}));
// The page is behind the dealer switch since alpha M2.9; its tabs ask for the switch, which is not what is tested here.
vi.mock('../hooks/useAccountCapabilities',()=>({useAccountCapabilities:()=>({dealerImport:true})}));

// The wantlist page has its own tests (CollectionWantlistPage.test.tsx) since it moved to the server (alpha M2.5).
describe('collection subpages',()=>{
  beforeEach(()=>{identity.user={userId:crypto.randomUUID()};vi.clearAllMocks();});
  it('prepares and persists an inventory draft without mock marketplace publishing',async()=>{
    await addToInventory(identity.user.userId,{id:'copy',issue:'Synthetic #1',currentGrade:'8.0',notes:'Test only'} as CollectionItem);
    render(<MemoryRouter><CollectionInventoryPage /></MemoryRouter>);
    fireEvent.click(await screen.findByRole('button',{name:'Prepare listing'}));
    fireEvent.change(screen.getByRole('textbox',{name:'Description for your sales site'}),{target:{value:'Local listing description'}});
    fireEvent.click(screen.getByRole('button',{name:'Save draft'}));
    expect(await screen.findByRole('status')).toHaveTextContent('saved');
    expect((await listInventory(identity.user.userId))[0].listingDraft).toBe('Local listing description');
    expect(screen.getByRole('button',{name:/Publish to sales site/})).toBeDisabled();
    expect(authFetchJson).not.toHaveBeenCalled();
  });
});

it('shows a completed-audit owned copy in inventory without a manual add', async () => {
  identity.user={userId:'audit-owner'};
  vi.mocked(getAllCollectionItems).mockResolvedValueOnce([{id:'server-copy',issue:'Green Lantern #50',publisher:'DC',collectionState:'owned',captureSubmissionId:'capture-one',dateAdded:1} as CollectionItem]);
  render(<MemoryRouter><CollectionInventoryPage /></MemoryRouter>);
  expect(await screen.findByText('Green Lantern #50')).toBeInTheDocument();
  expect(getAllCollectionItems).toHaveBeenCalledWith('audit-owner');
});
