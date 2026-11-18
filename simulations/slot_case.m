% Simplified silicon-slot electromagnetic model.
% Dimensions are in mm. Material properties are provisional.

clear;
pkg load csxcad;
pkg load openems;

case_dir = getenv('OPENEMS_CASE');
case_type = getenv('OPENEMS_MODE');

assert(~isempty(case_dir), 'OPENEMS_CASE is missing.');
assert(any(strcmp(case_type, {'reference', 'silicon'})), ...
    'OPENEMS_MODE must be reference or silicon.');
assert(exist(case_dir, 'dir') == 7, 'Case directory is missing.');

cd(case_dir);
assert(exist('slot.xml', 'file') == 0, ...
    'Use a fresh directory for each run.');

% Geometry and material.
L = 20;
gap = 0.5;
height = 1.5;
rail_width = 2;
eps_si = 11.7;
outer_y = gap/2 + rail_width;

% Frequency and stopping criteria.
f0 = 37.4e9;
fc = 5e9;
FDTD = InitFDTD('NrTs', 30000, 'EndCriteria', 1e-5);
FDTD = SetGaussExcite(FDTD, f0, fc);
FDTD = SetBoundaryCond(FDTD, ...
    {'PML_8', 'PML_8', 'PML_8', 'PML_8', 'PML_8', 'PML_8'});

CSX = InitCSX();

% Identical mesh for both reference and silicon cases.
% Air clearance is 3 mm before the additional PML cells.
% Slot has eight cells across its width.
mesh.x = -3:0.125:(L+3);
mesh.y = unique([ ...
    (-outer_y-3):0.125:(-gap/2), ...
    (-gap/2):0.0625:(gap/2), ...
    (gap/2):0.125:(outer_y+3)]);
mesh.z = -3:0.125:(height+3);
mesh = AddPML(mesh, 8);
CSX = DefineRectGrid(CSX, 1e-3, mesh);

% Only the material changes between the two cases.
if strcmp(case_type, 'silicon')
    CSX = AddMaterial(CSX, 'silicon');
    CSX = SetMaterialProperty(CSX, 'silicon', ...
        'Epsilon', eps_si, 'Kappa', 0);

    CSX = AddBox(CSX, 'silicon', 10, ...
        [0, -outer_y, 0], [L, -gap/2, height]);

    CSX = AddBox(CSX, 'silicon', 10, ...
        [0, gap/2, 0], [L, outer_y, height]);
end

% Total-field/scattered-field source boundary.
% Entire structure lies inside; all six source faces lie in air.
CSX = AddPlaneWaveExcite(CSX, 'incident', ...
    [1, 0, 0], [0, 1, 0], f0);

CSX = AddBox(CSX, 'incident', 0, ...
    [-1.5, -outer_y-1.5, -1.5], ...
    [L+1.5, outer_y+1.5, height+1.5]);

% Complex E-field at the slot mid-height.
% Exclude material interfaces and rail-end edges from the sampled region.
% This interior region is smaller than the full 20 x 0.5 mm plane.
sample_start = [0.125, -gap/2+0.0625, height/2];
sample_stop  = [L-0.125, gap/2-0.0625, height/2];

CSX = AddDump(CSX, 'E_slot', ...
    'DumpType', 10, 'Frequency', f0, ...
    'FileType', 1, 'DumpMode', 1);
CSX = AddBox(CSX, 'E_slot', 0, sample_start, sample_stop);

WriteOpenEMS('slot.xml', FDTD, CSX);

save('-mat7-binary', 'config.mat', ...
    'case_type', 'L', 'gap', 'height', 'rail_width', ...
    'eps_si', 'f0', 'fc', 'mesh', 'sample_start', 'sample_stop');

nx = numel(mesh.x)-1;
ny = numel(mesh.y)-1;
nz = numel(mesh.z)-1;
fprintf('Case: %s\n', case_type);
fprintf('Mesh: %d x %d x %d = %d cells\n', nx, ny, nz, nx*ny*nz);

tic;
status = system( ...
    'openEMS slot.xml --numThreads=2 > solver.log 2>&1');
elapsed = toc;

fid = fopen('run_status.txt', 'w');
assert(fid >= 0, 'Cannot write run status.');
fprintf(fid, 'case=%s\n', case_type);
fprintf(fid, 'solver_exit_code=%d\n', status);
fprintf(fid, 'solver_wall_seconds=%.6f\n', elapsed);
fclose(fid);

assert(status == 0, 'Solver failed. Inspect solver.log.');

files = dir('E_slot*.h5');
assert(~isempty(files), 'No frequency-domain field file was produced.');

fprintf('Solver completed in %.2f seconds.\n', elapsed);
disp('Field files:');
disp({files.name});
disp('Check solver.log for decay criterion before accepting results.');

