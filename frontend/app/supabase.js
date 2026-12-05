import { createClient } from "@supabase/supabase-js";

// ponytail: browser-only client; swap for @supabase/ssr once a server route needs the session.
export const supabase = createClient(process.env.NEXT_PUBLIC_SUPABASE_URL, process.env.NEXT_PUBLIC_SUPABASE_ANON_KEY);
