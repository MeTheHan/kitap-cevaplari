import fs from 'node:fs';
import path from 'node:path';

export interface AnswerItem {
  label: string;
  answer: string;
  alt_answers?: string[];
  explanation?: string;
}

export interface ChartData {
  kind: 'bar' | 'line' | 'pie';
  title: string;
  x_label?: string;
  y_label?: string;
  labels: string[];
  values: number[];
  unit?: string;
}

export interface ActivityBlock {
  title: string;
  type: 'qa' | 'fill_blank' | 'table' | 'matching' | 'multiple_choice' | 'true_false' | 'diagram';
  items: AnswerItem[];
  table_headers?: string[];
  table_rows?: string[][];
  chart?: ChartData | null;
  svg_diagram?: string;
  note?: string;
}

export interface PageAnswer {
  page: number;
  pdf_page?: number;
  qa_verified?: boolean;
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
  archived?: boolean;
  updated_at?: string;
}

export interface BookDetail extends Omit<BookSummary, 'answer_page_count' | 'pages'> {
  pdf_hash?: string;
  pages: Record<string, PageAnswer>;
}

export interface BookQueueStatus {
  book_id: string;
  grade: number;
  grade_slug: string;
  grade_label: string;
  subject: string;
  title: string;
  book_slug: string;
  status: 'completed' | 'in_progress' | 'queued';
  processed_pages: number;
  total_pdf_pages: number;
  answer_page_count: number;
  pct: number;
}

export interface PipelineStatusSummary {
  total_books: number;
  completed_books: number;
  in_progress_books: number;
  queued_books: number;
  total_answer_pages: number;
  qa_score_pct: number | null;
  qa_verified_pages: number;
  updated_at: string | null;
  items: BookQueueStatus[];
}

const DATA_DIR = path.resolve(process.cwd(), '..', 'data');
const BOOKS_INDEX_PATH = path.join(DATA_DIR, 'books.json');
const ANSWERS_DIR = path.join(DATA_DIR, 'answers');
const SOURCES_PATH = path.join(DATA_DIR, 'sources.json');
const MANIFEST_PATH = path.join(DATA_DIR, 'manifest.json');
const QA_REPORT_PATH = path.join(DATA_DIR, 'qa_report.json');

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

function readJsonSafe<T>(filePath: string, fallback: T): T {
  if (!fs.existsSync(filePath)) return fallback;
  try {
    const raw = fs.readFileSync(filePath, 'utf-8').replace(/^\uFEFF/, '');
    return JSON.parse(raw) as T;
  } catch {
    return fallback;
  }
}

export function getAllBooks(): BookSummary[] {
  const raw = readJsonSafe<{ books?: BookSummary[] }>(BOOKS_INDEX_PATH, {});
  return raw.books || [];
}

export function getBooksByGrade(gradeSlug: string): BookSummary[] {
  return getAllBooks().filter((b) => b.grade_slug === gradeSlug);
}

export function getBookDetail(bookId: string): BookDetail | null {
  const filePath = path.join(ANSWERS_DIR, `${bookId}.json`);
  return readJsonSafe<BookDetail | null>(filePath, null);
}

export function getPipelineStatus(): PipelineStatusSummary {
  const sourcesRaw = readJsonSafe<{ sources?: Array<Record<string, any>>; updated_at?: string }>(SOURCES_PATH, {});
  const manifestRaw = readJsonSafe<{ books?: Record<string, any> }>(MANIFEST_PATH, {});
  const qaRaw = readJsonSafe<{ quality_score_pct?: number; qa_verified_pages?: number } | null>(QA_REPORT_PATH, null);
  const liveBooks = getAllBooks();

  const liveById = new Map(liveBooks.map((b) => [b.book_id, b]));
  const manifestBooks = manifestRaw.books || {};
  const sources = sourcesRaw.sources || [];

  const items: BookQueueStatus[] = sources.map((s) => {
    const id = String(s.book_id);
    const m = manifestBooks[id];
    const live = liveById.get(id);
    const processed = Array.isArray(m?.processed_pdf_pages) ? m.processed_pdf_pages.length : 0;
    const totalPdf = Number(m?.total_pdf_pages || 0);
    const completed = Boolean(m?.completed);

    let status: BookQueueStatus['status'] = 'queued';
    if (completed) status = 'completed';
    else if (processed > 0 || (live && live.answer_page_count > 0)) status = 'in_progress';

    const pct = completed
      ? 100
      : totalPdf > 0
        ? Math.min(99, Math.round((processed / totalPdf) * 100))
        : 0;

    return {
      book_id: id,
      grade: Number(s.grade),
      grade_slug: String(s.grade_slug),
      grade_label: String(s.grade_label),
      subject: String(s.subject),
      title: String(s.title),
      book_slug: String(s.book_slug),
      status,
      processed_pages: processed,
      total_pdf_pages: totalPdf,
      answer_page_count: live?.answer_page_count || 0,
      pct,
    };
  });

  const completedBooks = items.filter((i) => i.status === 'completed').length;
  const inProgressBooks = items.filter((i) => i.status === 'in_progress').length;
  const queuedBooks = items.filter((i) => i.status === 'queued').length;
  const totalAnswerPages = liveBooks.reduce((acc, b) => acc + b.answer_page_count, 0);

  return {
    total_books: items.length,
    completed_books: completedBooks,
    in_progress_books: inProgressBooks,
    queued_books: queuedBooks,
    total_answer_pages: totalAnswerPages,
    qa_score_pct: qaRaw?.quality_score_pct ?? null,
    qa_verified_pages: qaRaw?.qa_verified_pages ?? 0,
    updated_at: sourcesRaw.updated_at || null,
    items,
  };
}
