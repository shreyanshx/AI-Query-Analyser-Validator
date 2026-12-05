/** Top navigation showing Database List, AI Query Workspace, and Logout. */

import { NavLink, useNavigate } from 'react-router-dom';

import { useAuth } from '../auth/AuthContext';

export function NavBar(): JSX.Element {
  const { username, logout } = useAuth();
  const navigate = useNavigate();

  function onLogout() {
    logout();
    navigate('/login', { replace: true });
  }

  return (
    <nav className="navbar">
      <div className="navbar-brand">AI Query Analyser &amp; Validator</div>
      <div className="navbar-links">
        <NavLink to="/databases">Databases</NavLink>
        <NavLink to="/workspace">AI Query Editor</NavLink>
      </div>
      <div className="navbar-user">
        <span className="iam-pill">IAM Read-Only Protected</span>
        {username && <span className="navbar-username">{username}</span>}
        <button type="button" className="link-button" onClick={onLogout}>
          Log out
        </button>
      </div>
    </nav>
  );
}
