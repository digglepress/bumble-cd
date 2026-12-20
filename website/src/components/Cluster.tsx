import React from 'react'

// Each device shares the same 2:1 isometric projection and connection grid.
function Server({ y, active = false }: { y: number; active?: boolean }) {
  return (
    <g transform={'translate(300 ' + y + ')'} strokeLinejoin="round" strokeWidth="2" stroke="#10396b">
      <path d="M-123 0v38L0 100l123-62V0" fill={active ? '#0456ce' : '#235292'} />
      <path d="M-123 0v38L0 100V62Z" fill={active ? '#093ca7' : '#092d61'} />
      <path d="M-123 0 0-62 123 0 0 62Z" fill={active ? '#3085fa' : '#d8ebff'} />
      <path
        d="M-114 0 0-57 114 0 0 57Z"
        stroke={active ? '#7ddcff' : '#fff'}
        strokeWidth="1.5"
        fill="none"
      />
      <g transform="matrix(1 .5 0 1 -110 26)" stroke="none">
        <circle r="4" fill="#54ebfa" />
        <circle cx="13" r="4" fill="#ffb33e" />
        <rect x="27" y="-3" width="40" height="6" rx="2" fill="#071e48" />
        {[76, 83, 90, 97].map((x) => (
          <rect key={x} x={x} y="-9" width="3" height="18" rx="1" fill="#648aba" />
        ))}
      </g>
      <g transform="matrix(1 -.5 0 1 18 73)" fill="none">
        {Array.from({ length: 13 }, (_, i) => (
          <path d={'M' + i * 5 + ' 0v-16'} key={i} />
        ))}
        <path d="M76-4h17" stroke="#7ceeff" strokeWidth="4" />
      </g>
    </g>
  )
}
function Cube({ x, y }: { x: number; y: number }) {
  return (
    <g
      transform={'translate(' + x + ' ' + y + ')'}
      stroke="#0e4272"
      strokeWidth="1.6"
      strokeLinejoin="round"
    >
      <path d="M-32-35 0-51 32-35 0-19Z" fill="#a0f2ff" />
      <path d="M-32-35 0-19V17L-32 1Z" fill="#11c7e2" />
      <path d="M32-35 0-19V17L32 1Z" fill="#008fbe" />
      <path d="m-16-43 32 16v12" fill="none" />
    </g>
  )
}

export default function Cluster() {
  return (
    <svg className="cluster" viewBox="0 0 600 480" aria-hidden="true">
      <defs>
        <pattern id="grid" width="80" height="40" patternUnits="userSpaceOnUse">
          <path d="M0 0 80 40M80 0 0 40" stroke="currentColor" strokeWidth=".85" fill="none" />
        </pattern>
        <radialGradient id="edge">
          <stop offset="45%" stopColor="white" />
          <stop offset="100%" stopColor="white" stopOpacity="0" />
        </radialGradient>
        <mask id="fade">
          <rect width="600" height="480" fill="url(#edge)" />
        </mask>
      </defs>
      <rect width="600" height="480" fill="url(#grid)" mask="url(#fade)" />
      <g fill="none" stroke="#6b9adc" strokeWidth="1.5" strokeDasharray="5 5">
        <path d="m300 250-198-99V99m198 151 202-101V91M300 232V37" />
        <path d="M177 116V260m246-144V260M300 169V350" />
      </g>
      <g fill="#ffb633" stroke="#153e76" strokeWidth="1.6">
        <circle cx="102" cy="98" r="6" />
        <circle cx="502" cy="91" r="6" />
        <circle cx="300" cy="37" r="6" />
      </g>
      <g fill="none" stroke="#0caaca" strokeWidth="3" strokeLinejoin="round">
        <path d="M104 332v-55l93-46M495 326v-55l-95-47M300 317v115l113-56M300 432l-124-62" />
      </g>
      <path d="m159 270 141 71 141-71-141-71Z" fill="#3664a6" opacity=".14" />
      <Server y={241} />
      <Server y={178} />
      <Server y={115} active />
      <g transform="matrix(1 .5 -1 .5 300 115)" fill="#fff">
        <path d="M-34-5v23h22V-5ZM-11-23v41h22v-41Zm23 11v30h22v-30Z" />
        <path d="M-34 24h68" stroke="#fff" strokeWidth="4" />
      </g>
      <path d="m26 350 89 44 91-45-89-45Zm405-15 67 34 67-34-67-33Z" fill="#3664a6" opacity=".13" />
      <Cube x={80} y={335} />
      <Cube x={150} y={335} />
      <Cube x={115} y={353} />
      <Cube x={115} y={312} />
      <g transform="translate(497 320)" stroke="#10396b" strokeWidth="2">
        {[0, -22, -44].map((y, i) => (
          <g key={y} transform={'translate(0 ' + y + ')'}>
            <path d="M-48 0v19a48 22 0 0 0 96 0V0" fill={i === 1 ? '#ee9312' : '#ffba38'} />
            <ellipse rx="48" ry="22" fill="#ffdb83" />
            <path d="M-35 20v5m7-1v5" strokeWidth="3" />
          </g>
        ))}
        <ellipse cy="-44" rx="32" ry="13" stroke="#db8710" fill="none" strokeWidth="1.3" />
      </g>
      {[176, 413, 300].map((x, i) => (
        <circle
          key={x}
          cx={x}
          cy={[370, 376, 432][i]}
          r="6"
          fill="#fff"
          stroke="#0caaca"
          strokeWidth="3"
        />
      ))}
    </svg>
  )
}
