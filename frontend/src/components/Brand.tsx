import logo from '../../../backend/app/assets/livenet-logo.png';

export function Brand() {
  return <div className="brand">
    <img className="brand-logo" src={logo} alt="" width={32} height={32} />
    LiveNet<span className="version">v2</span>
  </div>;
}
