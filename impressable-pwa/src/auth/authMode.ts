// The sign-in mode of this bundle. The one place the app asks; the rule is in authProfile.ts.
import { devAuthFallback, devUserHeader, strictAuth } from './authProfile';

export const strictAuthEnabled = (): boolean => strictAuth(import.meta.env);
export const devAuthFallbackAllowed = (): boolean => devAuthFallback(import.meta.env);
export const devUserHeaderAllowed = (): boolean => devUserHeader(import.meta.env);
