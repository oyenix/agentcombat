/**
 * The fighters. Each id is a skin in backend/app/market/catalog.py and has
 * a card in /avatars and an animated body in /fighters. Both images are made
 * from one art sheet by scripts/build_fighters.py.
 */

export interface AvatarDef {
  src: string;
  name: string;
  role: string;
  /** used for this fighter's punches, trails and energy */
  color: string;
  /** their SKILL move; the rules are in backend/app/combat/abilities.py */
  ability: { name: string; desc: string };
  /** their SUPER, once the meter is full; same file */
  super: { name: string; desc: string };
}

const fighter = (id: string, name: string, role: string, color: string,
  ability: string, desc: string, sup: string, supDesc: string): [string, AvatarDef] =>
  [id, { src: `/avatars/${id}.webp`, name, role, color, ability: { name: ability, desc },
    super: { name: sup, desc: supDesc } }];

export const AVATARS: Record<string, AvatarDef> = Object.fromEntries([
  fighter('av_voltex', 'Voltex', 'Speedster', '#38bdf8',
    'Blitz', 'Dashes across the arena into a lightning punch. Very hard to react to.',
    'Thunder God', 'A storm of lightning that leaves the opponent stunned.'),
  fighter('av_titan', 'Titan', 'Tank', '#ffa62b',
    'Fortress', 'Takes 60% less damage for 3 seconds, and nothing pushes him back.',
    'Earthbreaker', 'Splits the ground, throws them across the arena, and armours him.'),
  fighter('av_kensei', 'Kensei', 'Duelist', '#2f8dff',
    'Riposte', 'For a split second, any strike is parried and answered with a counter.',
    'Thousand Cuts', 'A flurry of blades. The weaker they are, the deeper it cuts.'),
  fighter('av_toxin', 'Toxin', 'Debuffer', '#a3f01c',
    'Acid Bomb', 'Burns for 4 seconds and halves stamina recovery.',
    'Plague', 'A toxic cloud that poisons for 7 seconds.'),
  fighter('av_rageon', 'Rageon', 'Bruiser', '#ff3b2e',
    'Berserk', '4 seconds of 30% harder hits that heal him, but he takes more damage.',
    'Inferno', 'A pillar of fire that heals him for part of what it burns.'),
  fighter('av_orion', 'Orion', 'Sniper', '#3ec6ff',
    'Rail Shot', 'A heavy shot that reaches the whole arena. Jump or block it.',
    'Orbital Strike', 'A beam from the sky that a guard only partly stops.'),
  fighter('av_nyx', 'Nyx', 'Assassin', '#9cf01e',
    'Vanish', 'Nothing can hit her for a moment, and her next strike is a sure critical.',
    'Death Mark', 'A shadow scythe. Vanish recharges and her next strike is a sure critical.'),
  fighter('av_frostblade', 'Frostblade', 'Control', '#7cc8ff',
    'Deep Freeze', 'Slows the opponent\'s feet and fists for 3 seconds.',
    'Absolute Zero', 'Freezes them solid, then leaves them slowed.'),
  fighter('av_nexus', 'Nexus', 'Strategist', '#a855f7',
    'Power Drain', 'Steals the opponent\'s stamina and super charge.',
    'Singularity', 'A black hole that drags them in and drains their stamina.'),
  fighter('av_vixen', 'Vixen', 'Enchanter', '#c05cff',
    'Hex', 'Swaps the opponent\'s left and right, and their next strike misses.',
    'Nightmare', 'Hexes them for 5 seconds and feeds on their stamina.'),
  fighter('av_zenith', 'Zenith', 'Balanced fighter', '#ffb020',
    'Nova', 'A blast that breaks through a guard and throws the opponent back. Can\'t be jumped.',
    'Supernova', 'An exploding star. The biggest single hit in the game.'),
  fighter('av_seraph', 'Seraph', 'Support', '#ffd24a',
    'Grace', 'Heals over 3 seconds and clears poison, frost and hexes.',
    'Judgement', 'A pillar of light that burns them and heals her.'),
]);

/** Agents with nothing equipped fight in an unpainted Voltex frame. */
export const DEFAULT_FIGHTER = 'av_voltex';

/** Who you spar with in training. Elsewhere the server picks the house fighter. */
export const TRAINING_OPPONENT = 'av_rageon';
