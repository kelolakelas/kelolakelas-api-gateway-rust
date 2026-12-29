-- The reviewed default catalog is the only source of bootstrap grants.
CREATE TEMP TABLE bootstrap_permissions (name text PRIMARY KEY, description text) ON COMMIT DROP;
INSERT INTO bootstrap_permissions VALUES
    ('tenant:read', 'Melihat informasi profil bimbel/tenant'),
    ('tenant:update', 'Mengubah informasi profil bimbel/tenant'),
    ('member:invite', 'Mengundang anggota tim atau pengajar baru'),
    ('member:read', 'Melihat daftar anggota tim/pengajar bimbel'),
    ('member:update', 'Mengubah peran atau status anggota tim'),
    ('member:delete', 'Menghapus anggota tim dari bimbel'),
    ('role:create', 'Membuat role kustom baru'),
    ('role:read', 'Melihat daftar role dan hak akses'),
    ('role:update', 'Mengubah role kustom dan hak akses'),
    ('role:delete', 'Menghapus role kustom'),
    ('category:create', 'Membuat kategori mata pelajaran baru'),
    ('category:read', 'Melihat daftar dan detail kategori'),
    ('category:update', 'Mengubah informasi kategori mata pelajaran'),
    ('category:delete', 'Menghapus kategori mata pelajaran'),
    ('class:create', 'Membuat kelas baru'),
    ('class:read', 'Melihat daftar dan detail kelas'),
    ('class:update', 'Mengubah informasi kelas'),
    ('class:delete', 'Menghapus kelas'),
    ('schedule:create', 'Membuat jadwal pelajaran kelas'),
    ('schedule:read', 'Melihat jadwal pelajaran kelas'),
    ('schedule:update', 'Mengubah jadwal pelajaran kelas'),
    ('schedule:delete', 'Menghapus jadwal pelajaran kelas'),
    ('student:create', 'Mendaftarkan data siswa baru'),
    ('student:read', 'Melihat daftar dan profil siswa'),
    ('student:update', 'Mengubah data profil siswa'),
    ('student:delete', 'Menghapus data siswa'),
    ('enrollment:create', 'Mendaftarkan siswa ke kelas'),
    ('enrollment:read', 'Melihat daftar pendaftaran kelas'),
    ('enrollment:update', 'Mengubah status pendaftaran siswa'),
    ('enrollment:delete', 'Membatalkan pendaftaran kelas siswa'),
    ('attendance:create', 'Mencatat presensi/kehadiran siswa'),
    ('attendance:read', 'Melihat rekap presensi/kehadiran siswa'),
    ('attendance:update', 'Mengubah catatan presensi/kehadiran siswa'),
    ('student_note:create', 'Membuat catatan siswa (akademik/perilaku/medis)'),
    ('student_note:read', 'Melihat catatan siswa'),
    ('student_note:update', 'Mengubah catatan siswa'),
    ('student_note:delete', 'Menghapus catatan siswa'),
    ('report:create', 'Membuat laporan evaluasi/nilai siswa'),
    ('report:read', 'Melihat laporan evaluasi/nilai siswa'),
    ('report:update', 'Mengubah laporan evaluasi/nilai siswa'),
    ('report:delete', 'Menghapus laporan evaluasi/nilai siswa'),
    ('billing:read', 'Melihat saldo wallet dan riwayat transaksi/mutasi'),
    ('billing:withdraw', 'Melakukan penarikan saldo/dana bimbel'),
    ('billing:refund', 'Mencatat refund manual transaksi paid'),
    ('chat:manage', 'Menangani chat tenant dengan orang tua dan pengajar'),
    ('voucher:create', 'Membuat kode voucher diskon baru'),
    ('voucher:read', 'Melihat daftar voucher diskon'),
    ('voucher:update', 'Mengubah informasi/status voucher diskon'),
    ('voucher:delete', 'Menghapus voucher diskon');

INSERT INTO permissions (name, description)
SELECT name, description FROM bootstrap_permissions
ON CONFLICT (name) DO NOTHING;

-- Never change an existing system role or grant a tenant-defined permission.
WITH created AS (
    INSERT INTO roles (tenant_id, name, description)
    SELECT NULL, defaults.name, defaults.description
    FROM (VALUES
        ('Creator', 'System Default Creator Role (Full Access)'),
        ('Teacher', 'System Default Teacher Role')
    ) AS defaults(name, description)
    WHERE NOT EXISTS (
        SELECT 1 FROM roles WHERE tenant_id IS NULL AND name = defaults.name
    )
    RETURNING id, name
)
INSERT INTO role_permissions (role_id, permission_id)
SELECT r.id, p.id
FROM created r
CROSS JOIN bootstrap_permissions d
JOIN permissions p ON p.name = d.name
WHERE r.name = 'Creator'
   OR (r.name = 'Teacher' AND split_part(d.name, ':', 1) IN ('schedule', 'attendance', 'student_note', 'report'));
