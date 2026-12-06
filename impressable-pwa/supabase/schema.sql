-- Create a table for public profiles
create table profiles (
  id uuid references auth.users on delete cascade not null primary key,
  email text,
  subscription_tier text default 'free',
  created_at timestamp with time zone default timezone('utc'::text, now()) not null,
  updated_at timestamp with time zone default timezone('utc'::text, now()) not null
);

-- Set up Row Level Security (RLS) for profiles
alter table profiles enable row level security;

create policy "Public profiles are viewable by everyone." on profiles
  for select using (true);

create policy "Users can insert their own profile." on profiles
  for insert with check (auth.uid() = id);

create policy "Users can update own profile." on profiles
  for update using (auth.uid() = id);

-- Create a table for user collections
create table collections (
  id uuid default gen_random_uuid() primary key,
  user_id uuid references auth.users on delete cascade not null,
  item_data jsonb not null,
  deleted boolean default false,
  created_at timestamp with time zone default timezone('utc'::text, now()) not null,
  updated_at timestamp with time zone default timezone('utc'::text, now()) not null
);

-- Set up RLS for collections
alter table collections enable row level security;

create policy "Users can view their own collections." on collections
  for select using (auth.uid() = user_id);

create policy "Users can insert their own collections." on collections
  for insert with check (auth.uid() = user_id);

create policy "Users can update their own collections." on collections
  for update using (auth.uid() = user_id);

create policy "Users can delete their own collections." on collections
  for delete using (auth.uid() = user_id);

-- Function to handle new user signup
create or replace function public.handle_new_user()
returns trigger as $$
begin
  insert into public.profiles (id, email)
  values (new.id, new.email);
  return new;
end;
$$ language plpgsql security definer;

-- Trigger to create profile on signup
create trigger on_auth_user_created
  after insert on auth.users
  for each row execute procedure public.handle_new_user();

-- ============================================================================
-- DEALER & PRESSER BUSINESS TABLES
-- Phase 2.5: Support for Dealer tier and Pressing Service Directory
-- ============================================================================

-- Pressing Services (vetted pressing businesses)
create table pressing_services (
  id uuid default gen_random_uuid() primary key,
  owner_id uuid references auth.users on delete set null, -- Optional: if presser has account
  
  -- Business info
  name text not null,
  slug text unique not null, -- URL-friendly identifier
  description text,
  website text,
  
  -- Pricing (stored as JSONB for flexibility)
  pricing jsonb default '{}',
  -- Example: {"standard": 20, "rush": 35, "cleaning": 10, "notes": "Volume discounts available"}
  
  -- Turnaround times (in business days)
  turnaround jsonb default '{}',
  -- Example: {"standard": {"min": 15, "max": 30}, "rush": {"min": 5, "max": 10}}
  
  -- Services offered
  services text[] default '{}',
  -- Example: ['standard_dry_press', 'cleaning', 'tear_seal']
  
  -- Capabilities
  accepts_raw boolean default true,
  accepts_slab_crack boolean default false,
  ships_international boolean default false,
  
  -- Trust signals
  vetted boolean default false,
  vetted_at timestamp with time zone,
  vetted_by uuid references auth.users,
  reputation text default 'new' check (reputation in ('excellent', 'good', 'new')),
  years_in_business integer,
  
  -- Contact info (JSONB for flexibility)
  contact jsonb default '{}',
  -- Example: {"email": "...", "phone": "...", "instagram": "@..."}
  
  -- Location
  city text,
  state text,
  country text default 'USA',
  
  -- Additional info
  specialties text[] default '{}',
  warnings text[] default '{}',
  
  -- Status
  active boolean default true,
  
  -- Timestamps
  created_at timestamp with time zone default timezone('utc'::text, now()) not null,
  updated_at timestamp with time zone default timezone('utc'::text, now()) not null
);

-- RLS for pressing_services
alter table pressing_services enable row level security;

-- Anyone can view active, vetted pressing services
create policy "Public can view vetted pressing services" on pressing_services
  for select using (active = true and vetted = true);

-- Owners can view their own services (even if not vetted yet)
create policy "Owners can view own pressing services" on pressing_services
  for select using (auth.uid() = owner_id);

-- Owners can update their own services
create policy "Owners can update own pressing services" on pressing_services
  for update using (auth.uid() = owner_id);

-- Only admins can insert/delete (handled via service role key)


-- Dealers (comic dealers/sellers using Dealer tier)
create table dealers (
  id uuid default gen_random_uuid() primary key,
  user_id uuid references auth.users on delete cascade not null unique,
  
  -- Business info
  business_name text,
  business_type text check (business_type in ('individual', 'llc', 'corporation', 'sole_proprietor')),
  
  -- Contact (separate from user email for business contact)
  business_email text,
  business_phone text,
  
  -- Online presence
  website text,
  ebay_store_url text,
  instagram_handle text,
  
  -- Location (for shipping/meetup)
  city text,
  state text,
  country text default 'USA',
  
  -- Dealer tier settings
  subscription_started_at timestamp with time zone,
  subscription_ends_at timestamp with time zone,
  monthly_grade_limit integer default 500,
  grades_used_this_month integer default 0,
  
  -- Stats (updated periodically)
  total_grades integer default 0,
  total_presses_recommended integer default 0,
  
  -- Preferences
  preferred_pressing_services uuid[] default '{}', -- References pressing_services.id
  auto_export_format text default 'csv' check (auto_export_format in ('csv', 'json', 'xlsx')),
  
  -- Status
  active boolean default true,
  verified boolean default false, -- Admin verified
  
  -- Timestamps
  created_at timestamp with time zone default timezone('utc'::text, now()) not null,
  updated_at timestamp with time zone default timezone('utc'::text, now()) not null
);

-- RLS for dealers
alter table dealers enable row level security;

-- Users can view their own dealer profile
create policy "Users can view own dealer profile" on dealers
  for select using (auth.uid() = user_id);

-- Users can insert their own dealer profile
create policy "Users can create own dealer profile" on dealers
  for insert with check (auth.uid() = user_id);

-- Users can update their own dealer profile
create policy "Users can update own dealer profile" on dealers
  for update using (auth.uid() = user_id);


-- Pressing Service Reviews (future: user ratings)
create table pressing_service_reviews (
  id uuid default gen_random_uuid() primary key,
  service_id uuid references pressing_services on delete cascade not null,
  user_id uuid references auth.users on delete cascade not null,
  
  -- Review content
  rating integer not null check (rating >= 1 and rating <= 5),
  title text,
  review_text text,
  
  -- Specifics
  turnaround_days integer, -- Actual turnaround experienced
  grade_improvement numeric(2,1), -- e.g., 0.5 grade bump
  
  -- Moderation
  approved boolean default false,
  approved_at timestamp with time zone,
  approved_by uuid references auth.users,
  
  -- Timestamps
  created_at timestamp with time zone default timezone('utc'::text, now()) not null,
  updated_at timestamp with time zone default timezone('utc'::text, now()) not null,
  
  -- One review per user per service
  unique(service_id, user_id)
);

-- RLS for reviews
alter table pressing_service_reviews enable row level security;

-- Anyone can view approved reviews
create policy "Public can view approved reviews" on pressing_service_reviews
  for select using (approved = true);

-- Users can view their own reviews
create policy "Users can view own reviews" on pressing_service_reviews
  for select using (auth.uid() = user_id);

-- Users can insert their own reviews
create policy "Users can create reviews" on pressing_service_reviews
  for insert with check (auth.uid() = user_id);

-- Users can update their own reviews
create policy "Users can update own reviews" on pressing_service_reviews
  for update using (auth.uid() = user_id);


-- Press Outcome Tracking (for ROI model feedback loop)
create table press_outcomes (
  id uuid default gen_random_uuid() primary key,
  user_id uuid references auth.users on delete cascade not null,
  
  -- Comic identification
  comic_title text not null,
  comic_issue text,
  comic_year integer,
  
  -- Before pressing
  pre_grade numeric(3,1) not null, -- App's predicted grade
  pre_grade_cgc numeric(3,1), -- If professionally graded before
  
  -- Pressing details
  pressing_service_id uuid references pressing_services,
  pressing_service_name text, -- Denormalized for services not in our DB
  press_date date,
  press_cost numeric(10,2),
  
  -- After pressing
  post_grade_predicted numeric(3,1), -- App's predicted post-press grade
  post_grade_actual numeric(3,1), -- Actual grade after pressing (user reported)
  post_grade_cgc numeric(3,1), -- If professionally graded after
  
  -- Outcome
  grade_improvement numeric(2,1) generated always as (
    coalesce(post_grade_cgc, post_grade_actual) - coalesce(pre_grade_cgc, pre_grade)
  ) stored,
  
  -- Sale info (optional, for full ROI calculation)
  sold boolean default false,
  sale_price numeric(10,2),
  sale_date date,
  
  -- Verification
  verified boolean default false, -- Admin verified with evidence
  evidence_urls text[], -- Links to CGC cert lookup, etc.
  
  -- Timestamps
  created_at timestamp with time zone default timezone('utc'::text, now()) not null,
  updated_at timestamp with time zone default timezone('utc'::text, now()) not null
);

-- RLS for press outcomes
alter table press_outcomes enable row level security;

-- Users can view their own outcomes
create policy "Users can view own press outcomes" on press_outcomes
  for select using (auth.uid() = user_id);

-- Users can insert their own outcomes
create policy "Users can create press outcomes" on press_outcomes
  for insert with check (auth.uid() = user_id);

-- Users can update their own outcomes
create policy "Users can update own press outcomes" on press_outcomes
  for update using (auth.uid() = user_id);

-- Aggregated/anonymized outcomes viewable by all (for ROI model training)
-- This would be handled via a view or function, not direct table access


-- Index for common queries
create index idx_pressing_services_vetted on pressing_services(vetted, active);
create index idx_pressing_services_slug on pressing_services(slug);
create index idx_dealers_user_id on dealers(user_id);
create index idx_press_outcomes_user_id on press_outcomes(user_id);
create index idx_press_outcomes_service on press_outcomes(pressing_service_id);
create index idx_reviews_service on pressing_service_reviews(service_id, approved);
