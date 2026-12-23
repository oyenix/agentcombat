-- Applied on every start; safe to repeat.
-- A schema of its own, not "public": Supabase serves "public" to anyone holding
-- the site's anon key, and these rows must never be reachable that way.
create schema if not exists wallet;

create table if not exists wallet.wallets (
  address               text primary key,            -- Base address, lowercase
  starknet_address      text not null unique,
  encrypted_seed        text not null,
  pin_hash              text,
  pin_failed            int  not null default 0,
  pin_locked_until      timestamptz,
  security_questions    text,                        -- JSON: question + answer hash
  security_failed       int  not null default 0,
  security_locked_until timestamptz,
  export_locked_until   timestamptz,
  created_at            timestamptz not null default now()
);

create table if not exists wallet.logins (
  provider text not null,
  uid      text not null,                            -- Supabase user id
  address  text not null references wallet.wallets(address),
  primary key (provider, uid)
);
create index if not exists logins_address on wallet.logins(address);

create table if not exists wallet.used_grants (
  jti        text primary key,
  expires_at timestamptz not null
);

create table if not exists wallet.events (
  id         bigint generated always as identity primary key,
  address    text not null,
  event      text not null,
  ip         text,
  created_at timestamptz not null default now()
);

alter table wallet.wallets     enable row level security;
alter table wallet.logins      enable row level security;
alter table wallet.used_grants enable row level security;
alter table wallet.events      enable row level security;
revoke all on schema wallet from public;
