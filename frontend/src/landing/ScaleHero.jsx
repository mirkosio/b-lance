import { useEffect, useMemo, useRef, useState } from 'react';
import { Canvas, useFrame, useThree } from '@react-three/fiber';
import * as THREE from 'three';

// Il calcolatore (Jinja, sotto la scena) manda un evento quando cambia:
// la scena resta indipendente e la pagina funziona anche senza 3D.
function useSplit() {
  const [split, setSplit] = useState({ total: 120, people: 4 });
  useEffect(() => {
    const onSplit = (event) => {
      if (event.detail && event.detail.total > 0) setSplit(event.detail);
    };
    window.addEventListener('bl-split', onSplit);
    return () => window.removeEventListener('bl-split', onSplit);
  }, []);
  return split;
}

function usePointer() {
  const pointer = useRef({ x: 0 });
  useEffect(() => {
    const onMove = (event) => {
      pointer.current.x = (event.clientX / window.innerWidth) * 2 - 1;
    };
    window.addEventListener('pointermove', onMove, { passive: true });
    return () => window.removeEventListener('pointermove', onMove);
  }, []);
  return pointer;
}

// Due corde a V che tengono il piatto: geometria calcolata a mano.
function Cords() {
  return (
    <>
      {[-1, 1].map((side) => (
        <mesh key={side} position={[side * 0.11, -0.21, 0]} rotation={[0, 0, side * 0.482]}>
          <cylinderGeometry args={[0.006, 0.006, 0.474, 8]} />
          <meshStandardMaterial color="#8f9a91" metalness={0.8} roughness={0.4} />
        </mesh>
      ))}
    </>
  );
}

function Pan({ children }) {
  return (
    <>
      <Cords />
      <mesh position={[0, -0.44, 0]}>
        <cylinderGeometry args={[0.3, 0.26, 0.04, 48]} />
        <meshPhysicalMaterial
          color="#dfe7dc"
          metalness={0.1}
          roughness={0.15}
          transparent
          opacity={0.42}
          clearcoat={1}
          clearcoatRoughness={0.2}
        />
      </mesh>
      <mesh position={[0, -0.42, 0]} rotation={[Math.PI / 2, 0, 0]}>
        <torusGeometry args={[0.3, 0.012, 12, 64]} />
        <meshStandardMaterial color="#aeb8b0" metalness={0.9} roughness={0.25} />
      </mesh>
      {children}
    </>
  );
}

// Polvere sospesa: pochi punti additivi, girano lenti. Niente loop che distrae.
function Dust({ reduced }) {
  const points = useRef();
  const positions = useMemo(() => {
    const array = new Float32Array(160 * 3);
    for (let i = 0; i < 160; i += 1) {
      array[i * 3] = (Math.random() - 0.5) * 4.4;
      array[i * 3 + 1] = Math.random() * 2.6 - 0.4;
      array[i * 3 + 2] = (Math.random() - 0.5) * 3.6 - 0.4;
    }
    return array;
  }, []);
  useFrame((state, delta) => {
    if (!points.current || reduced) return;
    points.current.rotation.y += delta * 0.02;
    points.current.position.y = Math.sin(state.clock.elapsedTime * 0.15) * 0.05;
  });
  return (
    <points ref={points}>
      <bufferGeometry>
        <bufferAttribute attach="attributes-position" args={[positions, 3]} />
      </bufferGeometry>
      <pointsMaterial
        size={0.016}
        color="#9dc3aa"
        transparent
        opacity={0.45}
        depthWrite={false}
        sizeAttenuation
        blending={THREE.AdditiveBlending}
      />
    </points>
  );
}

// Cose del gruppo che galleggiano intorno alla bilancia: monete e scontrini.
// Sono i simboli dell'app (soldi e spese), non decorazione a caso.
function FloatingCoins({ reduced }) {
  const group = useRef();
  const bits = useMemo(
    () => Array.from({ length: 11 }, (_, i) => ({
      kind: i % 3 === 2 ? 'receipt' : 'coin',
      angle: (i / 11) * Math.PI * 2,
      radius: 1.5 + (i % 3) * 0.3,
      y: 0.35 + ((i * 0.37) % 1.2),
      speed: 0.05 + (i % 4) * 0.012,
      spin: (i % 5) * 0.4,
    })),
    [],
  );
  useFrame((state) => {
    if (!group.current || reduced) return;
    const time = state.clock.elapsedTime;
    group.current.children.forEach((bit, i) => {
      const c = bits[i];
      const t = time * c.speed + c.angle;
      bit.position.set(Math.cos(t) * c.radius, c.y + Math.sin(t * 2) * 0.08, Math.sin(t) * c.radius * 0.55 - 0.4);
      bit.rotation.set(
        c.kind === 'coin' ? Math.PI / 2 + Math.sin(t) * 0.4 : Math.sin(t) * 0.5,
        t + c.spin,
        c.kind === 'coin' ? 0 : Math.cos(t) * 0.4,
      );
    });
  });
  return (
    <group ref={group}>
      {bits.map((c, i) => (
        <mesh key={i}>
          {c.kind === 'coin' ? (
            <cylinderGeometry args={[0.06, 0.06, 0.012, 24]} />
          ) : (
            <boxGeometry args={[0.16, 0.004, 0.11]} />
          )}
          <meshStandardMaterial
            color={c.kind === 'coin' ? '#cfd6cf' : '#e9ede3'}
            metalness={c.kind === 'coin' ? 0.8 : 0.1}
            roughness={c.kind === 'coin' ? 0.3 : 0.7}
            transparent
            opacity={c.kind === 'coin' ? 0.4 : 0.28}
          />
        </mesh>
      ))}
    </group>
  );
}

// Ambiente luci costruito in locale con pannelli emissivi e PMREM:
// fa rimbalzare la salvia sul metallo senza scaricare nessun HDR.
function StudioEnvironment() {
  const { scene, gl } = useThree();
  useEffect(() => {
    const pmrem = new THREE.PMREMGenerator(gl);
    const room = new THREE.Scene();
    const panels = [
      { color: '#f4efe6', intensity: 3, position: [0, 3, 2], scale: [8, 3, 1], rotationY: 0 },
      { color: '#9dc3aa', intensity: 1.4, position: [-4, 1, 1], scale: [5, 2, 1], rotationY: Math.PI / 2 },
      { color: '#3d5145', intensity: 0.8, position: [4, 0.5, -1], scale: [5, 2, 1], rotationY: -Math.PI / 2 },
    ];
    panels.forEach(({ color, intensity, position, scale, rotationY }) => {
      const panel = new THREE.Mesh(
        new THREE.PlaneGeometry(1, 1),
        new THREE.MeshBasicMaterial({ color: new THREE.Color(color).multiplyScalar(intensity) }),
      );
      panel.position.set(...position);
      panel.scale.set(...scale);
      panel.rotation.y = rotationY;
      room.add(panel);
    });
    const envMap = pmrem.fromScene(room, 0.04).texture;
    scene.environment = envMap;
    return () => {
      scene.environment = null;
      envMap.dispose();
      pmrem.dispose();
    };
  }, [scene, gl]);
  return null;
}

function Scale({ total, people, reduced }) {
  const root = useRef();
  const beam = useRef();
  const leftPan = useRef();
  const rightPan = useRef();
  const pointer = usePointer();
  const spring = useRef({ angle: 0, velocity: 0 });
  const panSpring = useRef({ left: { angle: 0, velocity: 0 }, right: { angle: 0, velocity: 0 } });
  const pointerSmooth = useRef(0);
  const entrance = useRef(reduced ? 1 : 0);

  // Ogni cambio di importo o persone dà un colpo alla bilancia:
  // oscilla e si livella da sola, come una vera. Al primo caricamento no.
  const firstRun = useRef(true);
  useEffect(() => {
    if (firstRun.current) {
      firstRun.current = false;
      return;
    }
    if (!reduced) spring.current.velocity += 3.4;
  }, [total, people, reduced]);

  useFrame((state, delta) => {
    const dt = Math.min(delta, 0.05);
    // Progresso dello scroll sull'hero pinnato: lo scrive main.jsx.
    const progress = reduced ? 0 : Math.min(1, Math.max(0, window.__blProgress || 0));
    const s = spring.current;
    // La bilancia oscilla seguendo la storia: si sbilancia e torna in pari.
    s.target = Math.sin(progress * Math.PI * 2) * 0.07;
    const pans = panSpring.current;
    if (reduced) {
      s.angle = 0;
      pans.left.angle = 0;
      pans.right.angle = 0;
    } else {
      // Molla morbida ma smorzata: oscillazione ampia, arresto netto.
      s.velocity += (-30 * (s.angle - s.target) - 6 * s.velocity) * dt;
      s.angle += s.velocity * dt;
      // I piatti hanno vita propria e vengono trascinati dall'asta:
      // restano quasi orizzontali ma dondolano, come veri piatti appesi.
      ['left', 'right'].forEach((key, i) => {
        const p = pans[key];
        p.velocity += (-34 * p.angle - 4.5 * p.velocity - s.velocity * (i === 0 ? 0.55 : 0.7)) * dt;
        p.angle += p.velocity * dt;
        p.angle = Math.max(-0.22, Math.min(0.22, p.angle));
      });
    }
    pointerSmooth.current += (pointer.current.x * 0.07 - pointerSmooth.current) * Math.min(1, dt * 6);
    const lean = s.angle + pointerSmooth.current;
    if (beam.current) beam.current.rotation.z = lean;
    if (leftPan.current) leftPan.current.rotation.z = -lean + pans.left.angle;
    if (rightPan.current) rightPan.current.rotation.z = -lean + pans.right.angle;
    if (root.current) {
      entrance.current = Math.min(1, entrance.current + dt / 0.9);
      const e = 1 - Math.pow(1 - entrance.current, 3);
      root.current.position.y = -0.55 - (1 - e) * 0.3;
      root.current.rotation.y = -0.3 + e * 0.3 + progress * 0.55 + pointer.current.x * 0.06;
    }
    // Camera guidata dallo scroll: orbita intorno alla scena e si regola
    // sull'aspetto del canvas, così la bilancia non esce mai dal frame.
    const halfH = Math.tan((state.camera.fov * Math.PI) / 360);
    const halfW = halfH * state.camera.aspect;
    const fit = Math.max(1.0 / halfH, 1.8 / halfW) * 1.1;
    const orbit = Math.sin(progress * Math.PI);
    state.camera.position.set(orbit * 0.5, 1.15 - progress * 0.08, fit + orbit * 0.25);
    state.camera.lookAt(0, 0.2, 0);
  });

  const coins = Math.min(people, 7);
  const coinRefs = useRef([]);
  const changeAt = useRef(0);

  useEffect(() => {
    changeAt.current = performance.now();
  }, [total, people]);

  useFrame(() => {
    const now = performance.now();
    coinRefs.current.forEach((mesh, i) => {
      if (!mesh) return;
      const target = i < coins ? 1 : 0;
      const delay = i < coins ? i * 0.06 : 0;
      const t = Math.min(1, Math.max(0, (now - changeAt.current) / 1000 - delay) / 0.35);
      const eased = 1 - Math.pow(1 - t, 3);
      const scale = target ? eased : 1 - eased;
      mesh.scale.setScalar(Math.max(0.0001, scale));
      mesh.visible = scale > 0.01;
    });
  });

  return (
    <group ref={root} position={[0.5, -0.55, 0]}>
      {/* basamento e colonna */}
      <mesh position={[0, 0.03, 0]}>
        <cylinderGeometry args={[0.55, 0.62, 0.06, 64]} />
        <meshStandardMaterial color="#232b25" metalness={0.7} roughness={0.35} />
      </mesh>
      <mesh position={[0, 0.07, 0]}>
        <cylinderGeometry args={[0.4, 0.46, 0.016, 64]} />
        <meshStandardMaterial color="#8f9a91" metalness={0.9} roughness={0.3} />
      </mesh>
      <mesh position={[0, 0.085, 0]} rotation={[Math.PI / 2, 0, 0]}>
        <torusGeometry args={[0.32, 0.008, 12, 64]} />
        <meshStandardMaterial color="#9dc3aa" metalness={0.4} roughness={0.3} />
      </mesh>
      <mesh position={[0, 0.78, 0]}>
        <cylinderGeometry args={[0.022, 0.034, 1.4, 32]} />
        <meshStandardMaterial color="#aeb8b0" metalness={0.9} roughness={0.32} />
      </mesh>
      <mesh position={[0, 1.48, 0]}>
        <sphereGeometry args={[0.05, 32, 32]} />
        <meshStandardMaterial color="#9dc3aa" metalness={0.6} roughness={0.2} />
      </mesh>

      {/* cerchio a terra: dà un piano alla scena */}
      <mesh rotation={[-Math.PI / 2, 0, 0]} position={[0, 0.002, 0]}>
        <ringGeometry args={[0.72, 0.98, 64]} />
        <meshBasicMaterial color="#9dc3aa" transparent opacity={0.07} />
      </mesh>

      {/* asta oscillante */}
      <group ref={beam} position={[0, 1.48, 0]}>
        <mesh rotation={[0, 0, Math.PI / 2]}>
          <cylinderGeometry args={[0.02, 0.02, 1.9, 24]} />
          <meshStandardMaterial color="#aeb8b0" metalness={0.9} roughness={0.3} />
        </mesh>
        {[-1, 1].map((side) => (
          <mesh key={side} position={[side * 0.95, 0, 0]}>
            <sphereGeometry args={[0.034, 24, 24]} />
            <meshStandardMaterial color="#9dc3aa" metalness={0.5} roughness={0.25} />
          </mesh>
        ))}

        <group ref={leftPan} position={[-0.95, 0, 0]}>
          <Pan>
            <mesh position={[0, -0.4, 0]} rotation={[0, 0.3, 0.06]}>
              <boxGeometry args={[0.34, 0.014, 0.22]} />
              <meshStandardMaterial color="#e9ede3" roughness={0.7} />
            </mesh>
            <mesh position={[0.02, -0.386, 0.01]} rotation={[0, 0.18, -0.03]}>
              <boxGeometry args={[0.3, 0.012, 0.2]} />
              <meshStandardMaterial color="#cfd6cf" roughness={0.8} />
            </mesh>
          </Pan>
        </group>

        <group ref={rightPan} position={[0.95, 0, 0]}>
          <Pan>
            {Array.from({ length: 7 }, (_, i) => (
              <mesh key={i} ref={(mesh) => { coinRefs.current[i] = mesh; }} position={[0, -0.4 + i * 0.022, 0]} rotation={[0, i * 0.7, 0]}>
                <cylinderGeometry args={[0.1, 0.1, 0.018, 36]} />
                <meshStandardMaterial color="#e9ede3" metalness={0.7} roughness={0.3} />
              </mesh>
            ))}
          </Pan>
        </group>
      </group>
    </group>
  );
}

export default function ScaleHero({ reduced = false }) {
  const split = useSplit();
  const host = useRef(null);
  const [active, setActive] = useState(true);

  // Fuori schermo il canvas non disegna: la batteria resta dov'è.
  useEffect(() => {
    const el = host.current;
    if (!el || !('IntersectionObserver' in window)) return;
    const io = new IntersectionObserver(([entry]) => setActive(entry.isIntersecting), {
      rootMargin: '160px',
    });
    io.observe(el);
    return () => io.disconnect();
  }, []);

  return (
    <div className="lp-stage-canvas" ref={host}>
      <Canvas
        dpr={[1, 1.5]}
        frameloop={active ? 'always' : 'never'}
        camera={{ position: [0, 1.15, 4.4], fov: 32 }}
        gl={{ antialias: false, alpha: true, powerPreference: 'high-performance', stencil: false }}
      >
        <ambientLight intensity={0.4} />
        <directionalLight position={[3, 5, 2]} intensity={1.6} color="#fff6ea" />
        <pointLight position={[-3.5, 1.5, -2]} intensity={22} color="#9dc3aa" distance={14} />
        <Scale total={split.total} people={split.people} reduced={reduced} />
        <Dust reduced={reduced} />
        <FloatingCoins reduced={reduced} />
        <StudioEnvironment />
      </Canvas>
    </div>
  );
}
