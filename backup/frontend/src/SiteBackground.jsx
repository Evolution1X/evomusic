import GradientASCII from './GradientASCII.jsx';

const COLORS = ['#1e3fd8', '#f6f8ff', '#a5d8ff', '#38bdf8'];

export default function SiteBackground(props) {
  return (
    <GradientASCII
      colors={COLORS}
      shape="horizon"
      characters=" =+xX0S8#@"
      cellSize={18}
      density={0.8}
      glow={0.25}
      speed={0.6}
      gradientOpacity={0.8}
      grain={0.06}
      className="site-bg"
      {...props}
    />
  );
}
