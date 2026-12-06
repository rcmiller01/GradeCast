export type Json =
    | string
    | number
    | boolean
    | null
    | { [key: string]: Json | undefined }
    | Json[]

export interface Database {
    public: {
        Tables: {
            profiles: {
                Row: {
                    id: string
                    email: string | null
                    subscription_tier: string
                    created_at: string
                    updated_at: string
                }
                Insert: {
                    id: string
                    email?: string | null
                    subscription_tier?: string
                    created_at?: string
                    updated_at?: string
                }
                Update: {
                    id?: string
                    email?: string | null
                    subscription_tier?: string
                    created_at?: string
                    updated_at?: string
                }
            }
            collections: {
                Row: {
                    id: string
                    user_id: string
                    item_data: Json
                    deleted: boolean
                    created_at: string
                    updated_at: string
                }
                Insert: {
                    id?: string
                    user_id: string
                    item_data: Json
                    deleted?: boolean
                    created_at?: string
                    updated_at?: string
                }
                Update: {
                    id?: string
                    user_id?: string
                    item_data?: Json
                    deleted?: boolean
                    created_at?: string
                    updated_at?: string
                }
            }
            pressing_services: {
                Row: {
                    id: string
                    owner_id: string | null
                    name: string
                    slug: string
                    description: string | null
                    website: string | null
                    pricing: Json
                    turnaround: Json
                    services: string[]
                    accepts_raw: boolean
                    accepts_slab_crack: boolean
                    ships_international: boolean
                    vetted: boolean
                    vetted_at: string | null
                    vetted_by: string | null
                    reputation: 'excellent' | 'good' | 'new'
                    years_in_business: number | null
                    contact: Json
                    city: string | null
                    state: string | null
                    country: string
                    specialties: string[]
                    warnings: string[]
                    active: boolean
                    created_at: string
                    updated_at: string
                }
                Insert: {
                    id?: string
                    owner_id?: string | null
                    name: string
                    slug: string
                    description?: string | null
                    website?: string | null
                    pricing?: Json
                    turnaround?: Json
                    services?: string[]
                    accepts_raw?: boolean
                    accepts_slab_crack?: boolean
                    ships_international?: boolean
                    vetted?: boolean
                    vetted_at?: string | null
                    vetted_by?: string | null
                    reputation?: 'excellent' | 'good' | 'new'
                    years_in_business?: number | null
                    contact?: Json
                    city?: string | null
                    state?: string | null
                    country?: string
                    specialties?: string[]
                    warnings?: string[]
                    active?: boolean
                    created_at?: string
                    updated_at?: string
                }
                Update: {
                    id?: string
                    owner_id?: string | null
                    name?: string
                    slug?: string
                    description?: string | null
                    website?: string | null
                    pricing?: Json
                    turnaround?: Json
                    services?: string[]
                    accepts_raw?: boolean
                    accepts_slab_crack?: boolean
                    ships_international?: boolean
                    vetted?: boolean
                    vetted_at?: string | null
                    vetted_by?: string | null
                    reputation?: 'excellent' | 'good' | 'new'
                    years_in_business?: number | null
                    contact?: Json
                    city?: string | null
                    state?: string | null
                    country?: string
                    specialties?: string[]
                    warnings?: string[]
                    active?: boolean
                    created_at?: string
                    updated_at?: string
                }
            }
            dealers: {
                Row: {
                    id: string
                    user_id: string
                    business_name: string | null
                    business_type: 'individual' | 'llc' | 'corporation' | 'sole_proprietor' | null
                    business_email: string | null
                    business_phone: string | null
                    website: string | null
                    ebay_store_url: string | null
                    instagram_handle: string | null
                    city: string | null
                    state: string | null
                    country: string
                    subscription_started_at: string | null
                    subscription_ends_at: string | null
                    monthly_grade_limit: number
                    grades_used_this_month: number
                    total_grades: number
                    total_presses_recommended: number
                    preferred_pressing_services: string[]
                    auto_export_format: 'csv' | 'json' | 'xlsx'
                    active: boolean
                    verified: boolean
                    created_at: string
                    updated_at: string
                }
                Insert: {
                    id?: string
                    user_id: string
                    business_name?: string | null
                    business_type?: 'individual' | 'llc' | 'corporation' | 'sole_proprietor' | null
                    business_email?: string | null
                    business_phone?: string | null
                    website?: string | null
                    ebay_store_url?: string | null
                    instagram_handle?: string | null
                    city?: string | null
                    state?: string | null
                    country?: string
                    subscription_started_at?: string | null
                    subscription_ends_at?: string | null
                    monthly_grade_limit?: number
                    grades_used_this_month?: number
                    total_grades?: number
                    total_presses_recommended?: number
                    preferred_pressing_services?: string[]
                    auto_export_format?: 'csv' | 'json' | 'xlsx'
                    active?: boolean
                    verified?: boolean
                    created_at?: string
                    updated_at?: string
                }
                Update: {
                    id?: string
                    user_id?: string
                    business_name?: string | null
                    business_type?: 'individual' | 'llc' | 'corporation' | 'sole_proprietor' | null
                    business_email?: string | null
                    business_phone?: string | null
                    website?: string | null
                    ebay_store_url?: string | null
                    instagram_handle?: string | null
                    city?: string | null
                    state?: string | null
                    country?: string
                    subscription_started_at?: string | null
                    subscription_ends_at?: string | null
                    monthly_grade_limit?: number
                    grades_used_this_month?: number
                    total_grades?: number
                    total_presses_recommended?: number
                    preferred_pressing_services?: string[]
                    auto_export_format?: 'csv' | 'json' | 'xlsx'
                    active?: boolean
                    verified?: boolean
                    created_at?: string
                    updated_at?: string
                }
            }
            pressing_service_reviews: {
                Row: {
                    id: string
                    service_id: string
                    user_id: string
                    rating: number
                    title: string | null
                    review_text: string | null
                    turnaround_days: number | null
                    grade_improvement: number | null
                    approved: boolean
                    approved_at: string | null
                    approved_by: string | null
                    created_at: string
                    updated_at: string
                }
                Insert: {
                    id?: string
                    service_id: string
                    user_id: string
                    rating: number
                    title?: string | null
                    review_text?: string | null
                    turnaround_days?: number | null
                    grade_improvement?: number | null
                    approved?: boolean
                    approved_at?: string | null
                    approved_by?: string | null
                    created_at?: string
                    updated_at?: string
                }
                Update: {
                    id?: string
                    service_id?: string
                    user_id?: string
                    rating?: number
                    title?: string | null
                    review_text?: string | null
                    turnaround_days?: number | null
                    grade_improvement?: number | null
                    approved?: boolean
                    approved_at?: string | null
                    approved_by?: string | null
                    created_at?: string
                    updated_at?: string
                }
            }
            press_outcomes: {
                Row: {
                    id: string
                    user_id: string
                    comic_title: string
                    comic_issue: string | null
                    comic_year: number | null
                    pre_grade: number
                    pre_grade_cgc: number | null
                    pressing_service_id: string | null
                    pressing_service_name: string | null
                    press_date: string | null
                    press_cost: number | null
                    post_grade_predicted: number | null
                    post_grade_actual: number | null
                    post_grade_cgc: number | null
                    grade_improvement: number | null
                    sold: boolean
                    sale_price: number | null
                    sale_date: string | null
                    verified: boolean
                    evidence_urls: string[] | null
                    created_at: string
                    updated_at: string
                }
                Insert: {
                    id?: string
                    user_id: string
                    comic_title: string
                    comic_issue?: string | null
                    comic_year?: number | null
                    pre_grade: number
                    pre_grade_cgc?: number | null
                    pressing_service_id?: string | null
                    pressing_service_name?: string | null
                    press_date?: string | null
                    press_cost?: number | null
                    post_grade_predicted?: number | null
                    post_grade_actual?: number | null
                    post_grade_cgc?: number | null
                    sold?: boolean
                    sale_price?: number | null
                    sale_date?: string | null
                    verified?: boolean
                    evidence_urls?: string[] | null
                    created_at?: string
                    updated_at?: string
                }
                Update: {
                    id?: string
                    user_id?: string
                    comic_title?: string
                    comic_issue?: string | null
                    comic_year?: number | null
                    pre_grade?: number
                    pre_grade_cgc?: number | null
                    pressing_service_id?: string | null
                    pressing_service_name?: string | null
                    press_date?: string | null
                    press_cost?: number | null
                    post_grade_predicted?: number | null
                    post_grade_actual?: number | null
                    post_grade_cgc?: number | null
                    sold?: boolean
                    sale_price?: number | null
                    sale_date?: string | null
                    verified?: boolean
                    evidence_urls?: string[] | null
                    created_at?: string
                    updated_at?: string
                }
            }
        }
    }
}
