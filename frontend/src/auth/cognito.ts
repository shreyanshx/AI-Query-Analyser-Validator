/**
 * Thin wrapper around amazon-cognito-identity-js.
 *
 * Uses a PUBLIC Cognito app client with NO client secret. Lazily constructs the
 * CognitoUserPool so missing local env vars produce a clear UI message instead
 * of crashing module evaluation.
 */

import {
  AuthenticationDetails,
  CognitoUser,
  CognitoUserAttribute,
  CognitoUserPool,
  CognitoUserSession,
  type ISignUpResult,
} from 'amazon-cognito-identity-js';

import { config } from '../config';

let poolInstance: CognitoUserPool | null = null;

function getUserPool(): CognitoUserPool {
  if (!config.cognitoUserPoolId || !config.cognitoAppClientId) {
    throw new Error(
      'Cognito is not configured (set VITE_COGNITO_USER_POOL_ID and VITE_COGNITO_APP_CLIENT_ID).',
    );
  }
  if (!poolInstance) {
    poolInstance = new CognitoUserPool({
      UserPoolId: config.cognitoUserPoolId,
      ClientId: config.cognitoAppClientId,
    });
  }
  return poolInstance;
}

export interface SessionTokens {
  accessToken: string;
  idToken: string;
  refreshToken: string;
  accessTokenExpiry: number;
}

function cognitoUser(email: string): CognitoUser {
  return new CognitoUser({ Username: email, Pool: getUserPool() });
}

function toSessionTokens(session: CognitoUserSession): SessionTokens {
  const accessToken = session.getAccessToken();
  return {
    accessToken: accessToken.getJwtToken(),
    idToken: session.getIdToken().getJwtToken(),
    refreshToken: session.getRefreshToken().getToken(),
    accessTokenExpiry: accessToken.getExpiration(),
  };
}

export function signUp(email: string, password: string): Promise<ISignUpResult> {
  const attributes = [new CognitoUserAttribute({ Name: 'email', Value: email })];
  return new Promise((resolve, reject) => {
    try {
      getUserPool().signUp(email, password, attributes, [], (err, result) => {
        if (err || !result) {
          reject(err ?? new Error('Sign-up failed'));
          return;
        }
        resolve(result);
      });
    } catch (err) {
      reject(err);
    }
  });
}

export function confirmSignUp(email: string, code: string): Promise<void> {
  return new Promise((resolve, reject) => {
    try {
      cognitoUser(email).confirmRegistration(code, true, (err) => {
        if (err) {
          reject(err);
          return;
        }
        resolve();
      });
    } catch (err) {
      reject(err);
    }
  });
}

export function resendCode(email: string): Promise<void> {
  return new Promise((resolve, reject) => {
    try {
      cognitoUser(email).resendConfirmationCode((err) => {
        if (err) {
          reject(err);
          return;
        }
        resolve();
      });
    } catch (err) {
      reject(err);
    }
  });
}

export function signIn(email: string, password: string): Promise<SessionTokens> {
  return new Promise((resolve, reject) => {
    try {
      const user = cognitoUser(email);
      const details = new AuthenticationDetails({ Username: email, Password: password });
      user.authenticateUser(details, {
        onSuccess: (session) => resolve(toSessionTokens(session)),
        onFailure: (err) => reject(err),
      });
    } catch (err) {
      reject(err);
    }
  });
}

export function signOut(): void {
  try {
    const user = getUserPool().getCurrentUser();
    if (user) {
      user.signOut();
    }
  } catch {
    // Ignore when pool is unconfigured.
  }
}

export function getCurrentUsername(): string | null {
  try {
    return getUserPool().getCurrentUser()?.getUsername() ?? null;
  } catch {
    return null;
  }
}

export function getSession(): Promise<SessionTokens> {
  let user: CognitoUser | null = null;
  try {
    user = getUserPool().getCurrentUser();
  } catch (err) {
    return Promise.reject(err);
  }
  if (!user) {
    return Promise.reject(new Error('No authenticated user'));
  }
  const activeUser = user;
  return new Promise((resolve, reject) => {
    activeUser.getSession((err: Error | null, session: CognitoUserSession | null) => {
      if (err || !session) {
        reject(err ?? new Error('No session'));
        return;
      }
      if (session.isValid()) {
        resolve(toSessionTokens(session));
        return;
      }
      const refreshToken = session.getRefreshToken();
      activeUser.refreshSession(refreshToken, (refreshErr, refreshed) => {
        if (refreshErr || !refreshed) {
          reject(refreshErr ?? new Error('Session refresh failed'));
          return;
        }
        resolve(toSessionTokens(refreshed));
      });
    });
  });
}

export function forgotPassword(email: string): Promise<void> {
  return new Promise((resolve, reject) => {
    try {
      cognitoUser(email).forgotPassword({
        onSuccess: () => resolve(),
        onFailure: (err) => reject(err),
      });
    } catch (err) {
      reject(err);
    }
  });
}

export function confirmForgotPassword(
  email: string,
  code: string,
  newPassword: string,
): Promise<void> {
  return new Promise((resolve, reject) => {
    try {
      cognitoUser(email).confirmPassword(code, newPassword, {
        onSuccess: () => resolve(),
        onFailure: (err) => reject(err),
      });
    } catch (err) {
      reject(err);
    }
  });
}
