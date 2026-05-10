import {
  BarChart3,
  Database,
  Info,
  KeyRound,
  MonitorCog,
  RadioTower,
  Share2,
  type LucideIcon,
} from 'lucide-react';

export type SettingsSection =
  | 'radio'
  | 'identities'
  | 'local'
  | 'database'
  | 'fanout'
  | 'statistics'
  | 'about';

export const SETTINGS_SECTION_ORDER: SettingsSection[] = [
  'radio',
  'identities',
  'local',
  'database',
  'fanout',
  'statistics',
  'about',
];

export const SETTINGS_SECTION_LABELS: Record<SettingsSection, string> = {
  radio: 'Radio',
  identities: 'Identities',
  local: 'Local Configuration',
  database: 'Database & Messaging',
  fanout: 'MQTT & Automation',
  statistics: 'Statistics',
  about: 'About',
};

export const SETTINGS_SECTION_ICONS: Record<SettingsSection, LucideIcon> = {
  radio: RadioTower,
  identities: KeyRound,
  local: MonitorCog,
  database: Database,
  fanout: Share2,
  statistics: BarChart3,
  about: Info,
};
