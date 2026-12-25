import fs from 'node:fs';
import path from 'node:path';

export interface AnswerItem {
  label: string;
  answer: string;
}

export interface ActivityBlock {
  title: string;
  type: 'qa' | 'fill_blank' | 'table' | 'matching' | 'multiple_choice' | 'true_false' | 'diagram';
  items: AnswerItem[];
  table_headers?: string[];
  table_rows?: string[][];
  svg_diagram?: string;
  note?: string;
}

export interface PageAnswer {
  page: number;
  pdf_page?: number;
  activities: ActivityBlock[];
}

export interface BookSummary {
  book_id: string;
  grade: number;
  grade_slug: string;
  grade_label: string;
  subject_slug: string;
  subject: string;
  publisher_slug: string;
  publisher: string;
  book_slug: string;
  title: string;
  answer_page_count: number;
  pages: number[];
  updated_at?: string;
}

export interface BookDetail extends Omit<BookSummary, 'answer_page_count' | 'pages'> {
  pdf_hash?: string;
  pages: Record<string, PageAnswer>;
}

const DATA_DIR = path.resolve(process.cwd(), '..', 'data');
const BOOKS_INDEX_PATH = path.join(DATA_DIR, 'books.json');
const ANSWERS_DIR = path.join(DATA_DIR, 'answers');

export const ALL_GRADES = [
  { grade: 5, slug: '5-sinif', label: '5. Sınıf', level: 'Ortaokul' },
  { grade: 6, slug: '6-sinif', label: '6. Sınıf', level: 'Ortaokul' },
  { grade: 7, slug: '7-sinif', label: '7. Sınıf', level: 'Ortaokul' },
  { grade: 8, slug: '8-sinif', label: '8. Sınıf', level: 'Ortaokul' },
  { grade: 9, slug: '9-sinif', label: '9. Sınıf', level: 'Lise' },
  { grade: 10, slug: '10-sinif', label: '10. Sınıf', level: 'Lise' },
  { grade: 11, slug: '11-sinif', label: '11. Sınıf', level: 'Lise' },
  { grade: 12, slug: '12-sinif', label: '12. Sınıf', level: 'Lise' },
];

export function withBase(route: string): string {
  const base = import.meta.env.BASE_URL || '/';
  const cleanBase = base.endsWith('/') ? base.slice(0, -1) : base;
  const cleanRoute = route.startsWith('/') ? route : `/${route}`;
  return `${cleanBase}${cleanRoute}`;
}

export function getAllBooks(): BookSummary[] {
  if (!fs.existsSync(BOOKS_INDEX_PATH)) return [];
  const raw = JSON.parse(fs.readFileSync(BOOKS_INDEX_PATH, 'utf-8'));
  return raw.books || [];
}

export function getBooksByGrade(gradeSlug: string): BookSummary[] {
  return getAllBooks().filter((b) => b.grade_slug === gradeSlug);
}

export function getBookDetail(bookId: string): BookDetail | null {
  const filePath = path.join(ANSWERS_DIR, `${bookId}.json`);
  if (!fs.existsSync(filePath)) return null;
  return JSON.parse(fs.readFileSync(filePath, 'utf-8'));
}
