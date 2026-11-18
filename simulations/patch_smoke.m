% Adapted from the openEMS Simple_Patch_Antenna tutorial.
% Original tutorial: Thorsten Liebig, openEMS project.

clear;
pkg load csxcad;
pkg load openems;
physical_constants;

% Use a fresh directory supplied by the launch command.
case_dir = getenv('OPENEMS_CASE');
assert(~isempty(case_dir), 'OPENEMS_CASE is not set.');
assert(exist(case_dir, 'dir') == 7, 'Case directory is missing.');
cd(case_dir);
assert(exist('patch.xml', 'file') == 0, 'Case already contains a model.');

% Dimensions in millimetres.
unit = 1e-3;
patch_width = 32;
patch_length = 40;
substrate_width = 60;
substrate_length = 60;
thickness = 1.524;
eps_r = 3.38;
conductivity = 1e-3 * 2*pi*2.45e9 * EPS0 * eps_r;
feed_x = -6;

% Broadband excitation and absorbing boundaries.
f0 = 2e9;
fc = 1e9;
FDTD = InitFDTD('NrTs', 30000, 'EndCriteria', 1e-4);
FDTD = SetGaussExcite(FDTD, f0, fc);
FDTD = SetBoundaryCond(FDTD, ...
    {'MUR', 'MUR', 'MUR', 'MUR', 'MUR', 'MUR'});

CSX = InitCSX();
mesh.x = [-100, 100];
mesh.y = [-100, 100];
mesh.z = [-50, linspace(0, thickness, 5), 100];

% Conducting patch.
CSX = AddMetal(CSX, 'patch');
CSX = AddBox(CSX, 'patch', 10, ...
    [-patch_width/2, -patch_length/2, thickness], ...
    [ patch_width/2,  patch_length/2, thickness]);

% Dielectric substrate.
CSX = AddMaterial(CSX, 'substrate');
CSX = SetMaterialProperty(CSX, 'substrate', ...
    'Epsilon', eps_r, 'Kappa', conductivity);
CSX = AddBox(CSX, 'substrate', 0, ...
    [-substrate_width/2, -substrate_length/2, 0], ...
    [ substrate_width/2,  substrate_length/2, thickness]);

% Ground plane.
CSX = AddMetal(CSX, 'gnd');
CSX = AddBox(CSX, 'gnd', 10, ...
    [-substrate_width/2, -substrate_length/2, 0], ...
    [ substrate_width/2,  substrate_length/2, 0]);

% Excited 50-ohm lumped port.
[CSX, port] = AddLumpedPort(CSX, 5, 1, 50, ...
    [feed_x, 0, 0], [feed_x, 0, thickness], [0, 0, 1], true);

% Geometry-aware mesh, following the installed tutorial.
mesh = DetectEdges(CSX, mesh, 'ExcludeProperty', 'patch');
mesh = DetectEdges(CSX, mesh, 'SetProperty', 'patch', ...
    '2D_Metal_Edge_Res', c0/(f0+fc)/unit/50);
mesh = SmoothMesh(mesh, c0/(f0+fc)/unit/20);
CSX = DefineRectGrid(CSX, unit, mesh);

fprintf('Mesh cells: %d x %d x %d\n', ...
    numel(mesh.x)-1, numel(mesh.y)-1, numel(mesh.z)-1);

WriteOpenEMS('patch.xml', FDTD, CSX);
save('-mat7-binary', 'model.mat', 'port', 'mesh');

% Call the solver directly so its exit status is checked.
tic;
status = system( ...
    'openEMS patch.xml --numThreads=2 > solver.log 2>&1');
solver_seconds = toc;
assert(status == 0, 'Solver failed: inspect solver.log.');

% Extract reflection coefficient and input impedance.
freq = linspace(1e9, 3e9, 501);
port = calcPort(port, '.', freq);
s11 = port.uf.ref ./ port.uf.inc;
zin = port.uf.tot ./ port.if.tot;

assert(all(isfinite(s11(:))), 'Non-finite S11 values.');
assert(all(isfinite(zin(:))), 'Non-finite impedance values.');

s11_db = 20*log10(max(abs(s11), 1e-15));
data = [freq(:), s11_db(:), real(zin(:)), imag(zin(:))];

fid = fopen('s11.csv', 'w');
assert(fid >= 0, 'Cannot create s11.csv.');
fprintf(fid, 'frequency_Hz,S11_dB,Zin_real_ohm,Zin_imag_ohm\n');
fprintf(fid, '%.12g,%.12g,%.12g,%.12g\n', data.');
fclose(fid);

[min_db, idx] = min(s11_db);
fid = fopen('summary.txt', 'w');
assert(fid >= 0, 'Cannot create summary.txt.');
fprintf(fid, 'solver_wall_seconds=%.6f\n', solver_seconds);
fprintf(fid, 'minimum_S11_dB=%.6f\n', min_db);
fprintf(fid, 'frequency_at_minimum_Hz=%.12g\n', freq(idx));
fprintf(fid, 'Note: inspect solver.log for convergence.\n');
fclose(fid);

fprintf('Solver wall time: %.3f seconds\n', solver_seconds);
fprintf('Minimum sampled S11: %.3f dB at %.6f GHz\n', ...
    min_db, freq(idx)/1e9);
disp('SMOKE TEST COMPLETED; CHECK SOLVER LOG FOR CONVERGENCE.');

