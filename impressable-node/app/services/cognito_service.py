"""
AWS Cognito Authentication Service.

Handles JWT token verification and user management for AWS deployments.
Falls back to mock authentication for local development.
"""

from __future__ import annotations

import os
from datetime import datetime
from typing import Optional

import jwt
from fastapi import HTTPException, status
from jwt import PyJWKClient

from app.core.auth_policy import auth_required, dev_auth_fallbacks_allowed


class CognitoService:
    """Service for AWS Cognito authentication."""

    def __init__(self):
        self.user_pool_id = os.getenv("COGNITO_USER_POOL_ID")
        self.client_id = os.getenv("COGNITO_CLIENT_ID")
        self.region = os.getenv("AWS_REGION", "us-east-1")
        self.cognito_endpoint = os.getenv("COGNITO_ENDPOINT")

        # Only initialize Cognito for production
        self.enabled = bool(self.user_pool_id and self.client_id)

        if self.enabled:
            # JWKS URL for token verification
            if self.cognito_endpoint:
                # LocalStack or custom endpoint
                self.jwks_url = f"{self.cognito_endpoint}/{self.user_pool_id}/.well-known/jwks.json"
                print(f"[Auth] Cognito enabled (LocalStack) for pool: {self.user_pool_id}")
            else:
                # Real AWS
                self.jwks_url = f"https://cognito-idp.{self.region}.amazonaws.com/{self.user_pool_id}/.well-known/jwks.json"
                print(f"[Auth] Cognito enabled for pool: {self.user_pool_id}")
            self.jwks_client = PyJWKClient(self.jwks_url)
        else:
            if dev_auth_fallbacks_allowed():
                print("[Auth] Cognito disabled - using mock authentication for development")
            else:
                print("[Auth] Cognito disabled - mock authentication is not allowed")

    def verify_token(self, token: str) -> dict:
        """
        Verify JWT token from Cognito.

        Returns decoded token payload with user info.
        Raises HTTPException if token is invalid.
        """
        if not self.enabled:
            if not dev_auth_fallbacks_allowed():
                raise auth_required("Cognito authentication is not configured")
            # Mock authentication for local development
            return self._mock_verify(token)

        try:
            # Get signing key from JWKS
            signing_key = self.jwks_client.get_signing_key_from_jwt(token)

            # Decode and verify token
            # LocalStack may not set audience/issuer correctly, so relax validation
            decode_options = {"verify_exp": True}
            decode_kwargs: dict = {
                "algorithms": ["RS256"],
                "options": decode_options,
            }
            if self.cognito_endpoint:
                # LocalStack: skip audience and issuer verification
                decode_options["verify_aud"] = False
                decode_options["verify_iss"] = False
            else:
                # Real AWS: verify audience
                decode_kwargs["audience"] = self.client_id

            payload = jwt.decode(
                token,
                signing_key.key,
                **decode_kwargs,
            )

            # Verify token_use claim (skip for LocalStack — may use "id" tokens)
            if not self.cognito_endpoint and payload.get("token_use") != "access":
                raise HTTPException(
                    status_code=status.HTTP_401_UNAUTHORIZED,
                    detail="Invalid token_use claim",
                )

            return payload

        except jwt.ExpiredSignatureError:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has expired"
            )
        except jwt.JWTError as e:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail=f"Invalid token: {str(e)}",
            )

    def get_user_from_token(self, token: str) -> dict:
        """
        Extract user information from verified token.

        Returns:
            dict with user_id, email, username
        """
        payload = self.verify_token(token)

        return {
            "user_id": payload.get("sub"),  # Cognito user ID (sub claim)
            "username": payload.get("username"),
            "email": payload.get("email"),
            "email_verified": payload.get("email_verified", False),
        }

    def _mock_verify(self, token: str) -> dict:
        """
        Mock token verification for local development.

        Accepts any token and returns a test user.
        """
        # Allow "test", "dev", or any Bearer token for development
        if token.startswith("Bearer "):
            token = token[7:]

        return {
            "sub": "dev_user_123",
            "username": "dev_user",
            "email": "dev@localhost",
            "email_verified": True,
            "token_use": "access",
            "exp": int((datetime.now().timestamp() + 36000)),  # 10 hours
        }


# Singleton instance
_cognito_service: Optional[CognitoService] = None


def get_cognito_service() -> CognitoService:
    """Get the singleton Cognito service."""
    global _cognito_service
    if _cognito_service is None:
        _cognito_service = CognitoService()
    return _cognito_service
