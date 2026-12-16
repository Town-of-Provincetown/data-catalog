/**
 * Zero-build browser & Node ESM coordinate reference system transformations for
 * Town of Provincetown maps (`EPSG:4326`, `EPSG:3857`, `EPSG:2249`, `EPSG:26986`,
 * and MacMillan local frames).
 *
 * Horizontal NAD83 <-> WGS84 datum shifts embed the complete, public-domain
 * NOAA/NGS New England HARN shift grid (`us_noaa_nehpgn.tif`, 25x25 float32
 * bilinear grid covering lon [-75.0, -69.0], lat [40.0, 46.0] at 0.25 deg
 * spacing; GeoTIFF SHA-256
 * `e243921d524576f4fd2826eb25da4cda278acb62702ff5e8115620661961af6d`;
 * Band 0 lat offset SHA-256
 * `ba7c2014153122a06caa099f0a6347c5446b6b72364ae8abcc0e843331825b39`;
 * Band 1 lon offset SHA-256
 * `0c40b1ff3531c68fa59a9c80116d9eaafee52a869faf61ea16193eefc2ea1a03`).
 *
 * Horizontal EPSG:2249 units strictly use the US Survey Foot (`1200 / 3937` m),
 * never the international foot (`0.3048` m), preventing the ~6.043 ft shift at
 * Provincetown.
 */

const DEG_TO_RAD = Math.PI / 180;
const RAD_TO_DEG = 180 / Math.PI;

// Exact US Survey Foot conversion factors (never use 0.3048 horizontally).
export const US_SURVEY_FT_TO_M = 1200 / 3937;
export const M_TO_US_SURVEY_FT = 3937 / 1200;

// GRS80 ellipsoid parameters for NAD83 / SPCS83 Massachusetts Mainland.
const A_GRS80 = 6378137.0;
const INV_F_GRS80 = 298.257222101;
const F_GRS80 = 1 / INV_F_GRS80;
const E2_GRS80 = 2 * F_GRS80 - F_GRS80 * F_GRS80;
const E_GRS80 = Math.sqrt(E2_GRS80);

// EPSG:2249 SPCS83 Massachusetts Mainland (LCC 2SP, US Survey Feet).
const LAT0_RAD = 41.0 * DEG_TO_RAD;
const LON0_RAD = -71.5 * DEG_TO_RAD;
const LAT1_RAD = (42 + 41 / 60) * DEG_TO_RAD;
const LAT2_RAD = (41 + 43 / 60) * DEG_TO_RAD;
const FE_2249_FTUS = 656166.667;
const FN_2249_FTUS = 2460625.0;
const X0_2249_M = FE_2249_FTUS * US_SURVEY_FT_TO_M; // 200000.0001016002 m
const Y0_2249_M = 750000.0; // Exact FN_2249_FTUS * 1200 / 3937
const X0_26986_M = 200000.0;

// Web Mercator (EPSG:3857) spherical projection constants.
const R_MERC = 6378137.0;
export const MAX_WEB_MERCATOR_LAT = 85.0511287798066;

// MacMillan local coordinate frames (Town World and Pier Local, ftUS).
const MACMILLAN_E0 = 1013485.78;
const MACMILLAN_N0 = 2846356.57;
const MACMILLAN_S0 = 291.05;
const MACMILLAN_AZ_DEG = 129.2025;
const MACMILLAN_AZ_RAD = MACMILLAN_AZ_DEG * DEG_TO_RAD;
const MACMILLAN_COS_AZ = Math.cos(MACMILLAN_AZ_RAD);
const MACMILLAN_SIN_AZ = Math.sin(MACMILLAN_AZ_RAD);

// Precompute LCC 2SP projection constants on GRS80.
function lccM(phi) {
  const s = Math.sin(phi);
  return Math.cos(phi) / Math.sqrt(1 - E2_GRS80 * s * s);
}

function lccT(phi) {
  const eSin = E_GRS80 * Math.sin(phi);
  return Math.tan(Math.PI / 4 - phi / 2) / Math.pow((1 - eSin) / (1 + eSin), E_GRS80 / 2);
}

const M1 = lccM(LAT1_RAD);
const M2 = lccM(LAT2_RAD);
const T0 = lccT(LAT0_RAD);
const T1 = lccT(LAT1_RAD);
const T2 = lccT(LAT2_RAD);
const LCC_N = (Math.log(M1) - Math.log(M2)) / (Math.log(T1) - Math.log(T2));
const LCC_F = M1 / (LCC_N * Math.pow(T1, LCC_N));
const LCC_RHO0 = A_GRS80 * LCC_F * Math.pow(T0, LCC_N);

// NOAA/NGS `us_noaa_nehpgn.tif` (25x25 float32 LE grid, RasterPixelIsPoint).
// Grid nodes: lon(col) = -75.0 + col * 0.25, lat(row) = 46.0 - row * 0.25.
const NEHPGN_COLS = 25;
const NEHPGN_ROWS = 25;
const NEHPGN_LON_MIN = -75.0;
const NEHPGN_LON_MAX = -69.0;
const NEHPGN_LAT_MIN = 40.0;
const NEHPGN_LAT_MAX = 46.0;
const NEHPGN_STEP_DEG = 0.25;

// Band 0: latitude_offset (arc-seconds, positive north), 625 float32 LE values.
const NEHPGN_DLAT_B64 =
  'wVjfOszs8zrPvvI6c/bOOplHfjpzMBs4QRGLujmbDrtF9Va7m+eIu8udmbtv9Zy7opqSu5P9c7tXkye7' +
  'ZtmTupIIjTld3bE6s9IkOy5WVDtycGk7229tO5HuZzs1CV47FeVSO5+u7jo5XgE7WHMAOybg1zo3GGo6' +
  'SRCuuRf03rohWUC7lNqLu2KBr7ufO8G7ebDFu1J/vbtZ/Ka70c1+u15jF7uy8ku6nFNJt00uxjq+3RI7' +
  'YHIjO7FpJTstJyE7ycsaO/ORFDvHSPY6/TMDOzj1ATuTGto6PkJNOqzIaLq8Vy2744t2uwDirrsYCti7' +
  'OC7ju/kx5ruh2uC7qRPQu0QZqrs3GGq7n67uuuC597oi/8w5jSeCOhrDnDohdqY6b5upOokMqzqDaK06' +
  '1zTvOrN78jo66ug6V3bBOuyEFzpvnuq6dsWMu5p3nLvwwta7ejgBvElm9btZpfS7NDDyu4l467tXYMi7' +
  'aTumu5D5gLvTFle7k1fnugdFc7qAme+5f4ciuZxQiDjHf4E5AyfbOfEr1jpivrw6Ka+VOp/oOjoAAAAA' +
  'pptEu0Jg5btCYOW7HLIBvKxXEbxCYOW7QmDlu0Jg5btCYOW7l4+kuwIOobvHZVy7ecl/u8H+a7tJTTu7' +
  'r7QMu61OzrrbiZK6IPBAugEYz7msArU6n3FhOnMwmzg7qpq6yChPuwkXcrvfbd6746WbvMYy/bs3NdC7' +
  'dji6uwhYq7tUjsm7OGivu+VhobuXrIq7u0ihu/YM4bvoacC7CjGXu/xWa7tU/jW7QnoKu18py7onoIm6' +
  'KeyiOm8SAzqL4eq5je21ugBV3LrxaGO7Cteju7x0E7yjdr+7ZK2hu4oipLsV5dK7pb8XvHCUvLsCLsi7' +
  '3UHsu1ml9Ls4ns+7fevDux/3rbukbJG7b55qu97kN7tevQq7qG3Duhcuqzr0wMc5/wWCusgoT7sSwM27' +
  'CtejuyxHyLuCyQ289KPhuwStwLtTWKm7XaPluw6777v6ff+7/yASvM1ZH7zysxG8Pnjtu33O3btN27+7' +
  '5sqgu9Iag7tWSk+7b/Ucuzjb3LpZwto6hj1tOr03BrYy6IS6MLwSu5w247utSw28cXQVvDV5yruJX7G7' +
  'QtDRuw73EbzrrQG8WRXhu+MYybs+z5+7mYMgvGwIDrzj++K7Tdu/uy0nobsm5IO7qRNQuxyVG7ugNNS6' +
  'sYYLO/eSxjqnJGs6LEfIOQAAAACvWpm6cO6vu3+g3Lu2Lcq7zCbAu/g407t5I/O7QxsAvE2BzLuPbgS8' +
  'btoMvAyP/bumm8S7Njy9u8CSq7v1Y5O70ZBxu4DTO7tIhwe7UYaqulvOJTsQyvs632qdOpQXmTllVm+6' +
  'v9L5uu0qJLtvEoO7ZcOauxbbpLtN27+78u7Iu1hzALxCYOW7J6UgvKfK97s4aK+7Q8ajuwrXo7uSW5O7' +
  '91h6u528SLtinhW7MevFumlxRrq4WTw7ZXAUO8SwwzpsCfk5ilhEurnfobosRAe7pptEu8YZQ7sx0ou7' +
  'PKOtuwjL2LshywK8QicEvERuBrzgEKq7TGtTu+JcQ7sUX227Mc5fu9MzPbvfxBC7AdvBuv8IQ7ooKbC3' +
  'HVtPO9+nKjsv3/o6J6CJOjBiH7g+y/O6xOqPumYWoboPmAe7hh1Gu4F2h7sHJcy7wXIEvP2GCbxWDUK8' +
  'q8/Vu8CyUrtvEgO7oTETuz/lGLuN8Pa6oG6guoANCLrysTs58zpiOjqtWzuDpTo7MSUSO/DfvDrJkc45' +
  'Jc6KusWtgro0uoO6cSGPuk63bLo095A6HVtPu8jOW7uY++S6YhHDuwAAAABvEgO7xt92ux9qW7uZfgm7' +
  'nFCIut4hRbnl0Q06MzSeOu3T8TrfbV47PgVAO+fgGTtz9s46gA0IOm8Sg7pEbDC6U8+CuvM6YroWpYS6' +
  'vLEguiAqjbqjA5K6DvU7umluhbpvEoO6bxIDu1hzgLsIBSW7L996uqiqUDlnnIY6p+fdOu9WFjt/ajw7' +
  'YwpWO75mOTv0+hM7X+y9OovhajkoLPG6bxKDOpUpZjqsxae2nNzvuk4rhbqTGtq4nmJVOrX+lrcAAAAA' +
  'iEk4um8SA7suczq7dLaAuvtzUTqGAOA6XmMXO9lAOjtVh1w7QkN/OzlhQjsdOyg7aAUGOzVDqjpdo2U5' +
  'owOSupKUdLoAAAAAbxKDupD5ALtvEgO7bxIDu28Sg7pSSR05bxKDO9kngDsIyBc7aCUtO42z6TpYOTQ7' +
  'No9DO4/fWzsv33o71/uNOzLLnju3DSM7dsUMO0Qy5Dprup464C0QOpxTybiMZI+6YcH9um8Sg7pvEoO6' +
  'nyKHukiHh7qsyOi4wAmFOkceCDtHHgg7pptEO28SA7sAAAAAv9L5OqabRDsMj307t9CVOyk/qTuf6Lo7' +
  'wJXsOmlxxjowYp865+NaOu6WZDlS0kO6kgiNukZ+/brHf4G6/TODum8Sg7owYp+3bxKDOpjbPTvAlew6' +
  'bxIDO1qCjDpvEoM6gNb8Os5vGDuTGlo7MLySO2a8rTs5YcI7Z0XUO/+RaTq8sSA6AyfbOS5TkzkAAAAA' +
  'bxKDujz59LpvEoO6AAAAAG8Sg7pvEoO6PDCAugAAAADtEP86QZoxu46wqLpD4wm6xXO2Ob6gBTvO+387' +
  'CtejO8QKtzsr3sg7PujZOwuW6jvqdYu5CtcjuluUWbono0q6ZtzUuS3QbroRje45gh9VuvFo47qpM/e6' +
  'FTwFu3GtdrpvEoM6xO1QO2wGuLl2UXS6PsvzufQ3ITpBtxc71qiHOwt9sDvzV8g7BJDaO5hO6zuQFfw7' +
  'vHfUulXeDrsQIS67baxEu6abRLtvEoO6pptEu3KKDrvEsEO7DjJJu22sRLsbTMO6lzjyOe3T8TonoAk6' +
  'WYXNuLkcLzn3zJI6AI8oO4F2hzuMMbA7acTMOzmX4jvIsfU7rBoEPJ+OR7s0g3i7d4GSu18JpLuKdaq7' +
  'rvGZuwTKprs+kpK7h8CRu0RMibvdQWy7ipIQu/IoFbo5mw46D37iOVNYqTkjhTI6RbjJOuXxNDuh9IU7' +
  '22ysOyY6yzuZZOQ7r5P6O4/jBzzAr5G7q6+uu2TNyLviP927davnuyYd5btXQ+K7QznRu7oVwruR1a27' +
  '4C2Quyl1SbthONe6Vd4OuntpCrh3TrM59UluOpNX5zpm+To7X9ODOzrnpzvYfcc7RwTjO5AV/DtmEQo8' +
  'w/S9u/wZ3rvogvq7ozsIvEdxDrzbFA+8R5MLvEvkArzyd++7zR/Tu3FXr7sXDoS7gZYuu6htw7qbyiK6' +
  'SRPvOIvhajqhgO06SrY6O8nogDs2WaM7jSrDO5Rt4Due6/s7XFQLPA==';

// Band 1: longitude_offset (arc-seconds, positive east), 625 float32 LE values.
const NEHPGN_DLON_B64 =
  'GT03uqBuILtjYYi7Gvm8uzav6ruJYQe8OIUVvD+tIrx+xC+88Go5vGFVPbzw3zy8JR87vLTLN7ypaCy8' +
  'vt0SvErs2rvytHy7No/Duc0GGTsJi4o7GT23Oy6p2jvNP/o76KMMPMVztjhB1766bENFu4OFk7s2PL27' +
  'v5zZu0Mc67sH6/+74/8OvEP+GbyGHxy8zQYZvIVBGbzcLx+832odvNP4BbzWWMK7PX9au7plhzrJdGg7' +
  '5PihO3rGvjtKmdQ7yXToOw74/DsiiHM6E5m5udyb37rus0q7u7iNu3+Horu1pKO70o2wuzwW27vvj/e7' +
  'd7rzu+5D3rvG/Ny7RWICvP3ZD7wEIO67BeCfu8goT7vbbCw70O6QO2tgqzseNLs79inHOwd40jtQ4947' +
  'EY3uOm+eajr/BQK59katuttsLLv93FC7W84luzrnJ7swD5m7z/i+u+Serrv0hnu7VB5duwGIu7tdhv+7' +
  'TMXGu0htYrtZhU26c/MNO8E7eTuGqpg7196nOwoUsTszF7g7hzO/OymSLztO0RE7NUbrOlJJnToAAACA' +
  'bxKDugAAAIAAAACAoRQtu+mYc7umm0S7bxKDugAAAICmm0S7OV6Bu0PjibvjxUK68KVwuntpijqwPTM7' +
  'qwV2O3RcjTvD1JY7ONibO2lRnzsHYlk7QFFZO5+ubjt0RpQ7EW3HO8nogDsq/u86bxKDuzbM0DoSUOE6' +
  '1m67OntpCjlQAEW7Q5CDuyo4vLrg88O62e2zOzS6Aztf7/46y9omO2uAUjuc3G87YFh+O51mgTusPIE7' +
  'IuJmO01ObTtjKn07l3V/O/bsOTtaaGc7bxIDO28SA7v2Ri07rfiGOyDwQDk+P4y6M8Sxu+pYJbsrwWI7' +
  'MEymO7Rbyzs02qo7R+Q7O1IsNzvRB0s7luxYO4/fWzvUf1Y7BrxMOzjbXDso72M7jSeCO19cqjsVG/M7' +
  'ppvEO94eBDu5HK866nULO6jHNjupaoI6je21OtsV+rkkDtk79fOmOwby7Dsjopg7ZMqHO4uHdzvJdGg7' +
  '9gxhO7fTVjsvGUc7sD0zOzSdHTskKz87fPIwO9zVKzsuczo7HhuBO7DlFTxfz9c78WWiO5Up5jvtEH87' +
  'uktiO/bv+js7cM46PV8zOx5RoTt5lMo8zy7fO+G2tjuHUKU7DWyVO33ogjtOel87E5k5OysYFTvPgeU6' +
  'DhIiO7ou/Do4Fak624kSOgAAAICvtAw7IazGOwqhgzt9IWQ7kIInO4o7Xjt2a5k7VpqUOzF72TtF1a87' +
  'KT8pPFGf5DtCYOU7jQ3dO0Lttzta1ZI71SVjOwCPKDtTW+o6NsmPOu9WFjvTFtc6ceSBOqMDEjp6bEs6' +
  'eJeLOj+LJTumm0Q7bxKDOk30+TrswSQ7KXXJOrr1mjsK16M7dzFNO2He4zumYA08SnsDPEJg5TtjJ7w7' +
  'RDaQO485Tzt/pAg7BvaYOr06xznFkBw7TKjgOtl6hjrX9+E5/wWCOMVztjjFdnc5AAAAgL06R7lfKUu6' +
  'IjmZuvMBgTt4J587/WmjO/dynzsx68U7d9fZO9/A5Dts6dE7vW2mOymVcDuNChw7dT+nOsVztjldo+W5' +
  'fPIwO9l6BjsoKbA69DchOjmbDrhhOFe6HNIoOsVztrjCGJG6I2ULu4Ko+7qL3qk7mDUxuUg0gTu/ub87' +
  'YHKjO24VxDumm8Q7czCbO6zIaDu6ohQ7NPeQOup1CzkM5i+6mDWxusxjTTsepCc7PsvzOjSDeDrmWjS5' +
  'i+FquAdFc7jtEH86UDqROUJg5bpxBCk7jrAoO/fMEjgQPpQ6tTS3O28SgzoK16M7ZhahOzqtWzsV5dI6' +
  '8KKvOdFBF7rNrKW6u/Huul5jF7s3GGo7I2hMO41HKTurBfY6MGVgOm8Sg7oPeyE5x58oO34BPTrbFfq5' +
  'ofQFuqabRLoMrGO7V5MnvKabxLlvEgO7AAAAgDuqmrlF8pW6btv3umDMFrvnHSe7O400u46TQrtrgFK7' +
  'ZJN8O/LRYjt1IkE7TMIFO82v5rjJ5NS7AAAAgC5TEzummAM7bhXEOSDwQLiITHm6w2druzrqaLumm0S7' +
  'CTiEu28SA7ugi4a7SFD8u0g3wrt1VaC7SkONu4pVg7sJVH+7goyAu7Qhfzu0PmU7/whDO0J6Cju6Lvw5' +
  'tmcWu1fQNLtvEgM7bxIDO/8FAjtvEoM6AAAAgG8SA7uztT67bxIDu/SGe7t9BH67xeOiu15LSLzRPeu7' +
  'SDfCu8gIqLv68Ze7qKePu3Rcjbt9XnE7gh9VOz1fMzspCQk7ndmuOpKRMzog8MA4kWIAO28SAztvEgM7' +
  'ARWOOr03hjpA2n+4EYotOmVWb7qmmAO7bxKDum8SgzpvEoO6xvmbuwrXo7sqApy7IeaSu9f7jbu7uI27' +
  'DthVO1VnNTv92Q87lq/LOt4ehDoeG4E6ppiDOgrXozpQOhE7HhsBO28SAzuFsQU7bxKDOhvVaboNqaK6' +
  'pptEu8mRTrkAAACADWwVuuW0J7vDZ2u78ndvuybDcbve53i7N4yCu7N4MTus4g07nFPJOq1OTjoAAACA' +
  'AAAAgMAJhTpvEgM7ppvEO6abRDumm0Q7dEJoOwrXozvBG9I6GED4usV297qsxSc5kgiNOvFlojpjRCK6' +
  'bxKDuk637LpODh+7BRZAu8MqXrvy6wc7lq/LOqH0hTqQ+QA6nFPJNzmbjriXOHI5mPijOmStITtIikg7' +
  '34eDO3QMyDtCYOU7f03WO6ZeNztivrw6ILb0OgoxFzswvBI7H2eaOopVAzp6bMu5KeyiulFmA7uZnjC7' +
  'QZqxOprNYzr67es5++oqOQAAAIBvEoO6bxKDOnHkgTrtEH86ofdGO3Qprjs1Rus78Q0FPHo4ATwAH7w7' +
  'Pj+MO75pejvXNG87RfVWO9UiIjskDtk6Rns8OsV2d7lhNZa64fACuwa5Czog8MA3U1vquZCFaLpQw7e6' +
  '8BkJu4WxBbrgLZA5rUuNOgr3Sjv7PbE7vFruO5xQCDypvQg86NztO419yTulorE7hCugOyGTjDuY+2Q7' +
  '36cqO4If1TrY9CA6LEfIuQzmr7o0gLe5G9VpujSAt7o8+fS68igVuzYGHbt88rC6avpsuabVkDqfjkc7' +
  'fnGpO+Ep5DvkoAQ8Q+MJPMWtAjxL5e07mifXOx6HwTu296k7R3GOO9ybXztSSR07fPKwOqq2mzkg8EC6' +
  '01Cjuovh6roNbBW71sguu/KxO7sr+y67G9XpuuAtELoC2IA6gjw7O3v5nTsAAtY7VFT9Ox0FCDxstQc8' +
  'x38BPJoK8Ttlxts7xhnDOz25pjufIoc7C2BKO6aYAzuc3G865lo0uQ==';

function decodeFloat32LEBase64(b64, expectedCount) {
  const bin = atob(b64);
  const byteLen = bin.length;
  if (byteLen !== expectedCount * 4) {
    throw new RangeError(`Unexpected HARN grid byte length: ${byteLen}`);
  }
  const buf = new ArrayBuffer(byteLen);
  const bytes = new Uint8Array(buf);
  for (let i = 0; i < byteLen; i += 1) {
    bytes[i] = bin.charCodeAt(i);
  }
  const view = new DataView(buf);
  const out = new Float64Array(expectedCount);
  for (let i = 0; i < expectedCount; i += 1) {
    out[i] = view.getFloat32(i * 4, true);
  }
  return out;
}

let _dlatGrid = null;
let _dlonGrid = null;

function getHarnGrids() {
  if (_dlatGrid === null) {
    const count = NEHPGN_COLS * NEHPGN_ROWS;
    _dlatGrid = decodeFloat32LEBase64(NEHPGN_DLAT_B64, count);
    _dlonGrid = decodeFloat32LEBase64(NEHPGN_DLON_B64, count);
  }
  return { dlat: _dlatGrid, dlon: _dlonGrid };
}

// Match PROJ GenericShiftGrid boundary tolerance (1e-7 rad ~= 5.73e-6 deg)
// so exact grid edge/corner points invert cleanly without boundary oscillation.
const NEHPGN_EDGE_EPS_DEG = 1e-7 * RAD_TO_DEG;

function isInsideHarnGrid(lonDeg, latDeg) {
  return (
    lonDeg >= NEHPGN_LON_MIN &&
    lonDeg <= NEHPGN_LON_MAX &&
    latDeg >= NEHPGN_LAT_MIN &&
    latDeg <= NEHPGN_LAT_MAX
  );
}

/**
 * Evaluate bilinear NAD83 -> WGS84 datum shift in degrees at (lonDeg, latDeg).
 * Returns [0, 0] outside the New England HARN grid (matching PROJ fallback [1]).
 */
function sampleNehpgnShiftDeg(lonDeg, latDeg) {
  if (
    lonDeg < NEHPGN_LON_MIN - NEHPGN_EDGE_EPS_DEG ||
    lonDeg > NEHPGN_LON_MAX + NEHPGN_EDGE_EPS_DEG ||
    latDeg < NEHPGN_LAT_MIN - NEHPGN_EDGE_EPS_DEG ||
    latDeg > NEHPGN_LAT_MAX + NEHPGN_EDGE_EPS_DEG
  ) {
    return [0, 0];
  }
  const clampedLon = Math.max(NEHPGN_LON_MIN, Math.min(NEHPGN_LON_MAX, lonDeg));
  const clampedLat = Math.max(NEHPGN_LAT_MIN, Math.min(NEHPGN_LAT_MAX, latDeg));
  const { dlat, dlon } = getHarnGrids();
  const colF = (clampedLon - NEHPGN_LON_MIN) / NEHPGN_STEP_DEG;
  const rowF = (NEHPGN_LAT_MAX - clampedLat) / NEHPGN_STEP_DEG;

  const c0 = Math.min(Math.floor(colF), NEHPGN_COLS - 2);
  const r0 = Math.min(Math.floor(rowF), NEHPGN_ROWS - 2);
  const c1 = c0 + 1;
  const r1 = r0 + 1;

  const tx = colF - c0;
  const ty = rowF - r0;
  const w00 = (1 - tx) * (1 - ty);
  const w10 = tx * (1 - ty);
  const w01 = (1 - tx) * ty;
  const w11 = tx * ty;

  const i00 = r0 * NEHPGN_COLS + c0;
  const i10 = r0 * NEHPGN_COLS + c1;
  const i01 = r1 * NEHPGN_COLS + c0;
  const i11 = r1 * NEHPGN_COLS + c1;

  const dLatArcsec = w00 * dlat[i00] + w10 * dlat[i10] + w01 * dlat[i01] + w11 * dlat[i11];
  const dLonArcsec = w00 * dlon[i00] + w10 * dlon[i10] + w01 * dlon[i01] + w11 * dlon[i11];

  return [dLonArcsec / 3600, dLatArcsec / 3600];
}

function nad83ToWgs84(lonDeg, latDeg) {
  const [dlon, dlat] = sampleNehpgnShiftDeg(lonDeg, latDeg);
  return [lonDeg + dlon, latDeg + dlat];
}

function wgs84ToNad83(lonDeg, latDeg) {
  const startedInside = isInsideHarnGrid(lonDeg, latDeg);
  let curLon = lonDeg;
  let curLat = latDeg;
  for (let iter = 0; iter < 10; iter += 1) {
    const evalLon = startedInside
      ? Math.max(NEHPGN_LON_MIN, Math.min(NEHPGN_LON_MAX, curLon))
      : curLon;
    const evalLat = startedInside
      ? Math.max(NEHPGN_LAT_MIN, Math.min(NEHPGN_LAT_MAX, curLat))
      : curLat;
    const [dlon, dlat] = sampleNehpgnShiftDeg(evalLon, evalLat);
    const nextLon = lonDeg - dlon;
    const nextLat = latDeg - dlat;
    if (Math.abs(nextLon - curLon) < 1e-14 && Math.abs(nextLat - curLat) < 1e-14) {
      return [nextLon, nextLat];
    }
    curLon = nextLon;
    curLat = nextLat;
  }
  return [curLon, curLat];
}

function assertFinitePair(x, y, label) {
  if (typeof x !== 'number' || typeof y !== 'number') {
    throw new TypeError(`${label}: expected numeric coordinates, got (${typeof x}, ${typeof y})`);
  }
  if (!Number.isFinite(x) || !Number.isFinite(y)) {
    throw new RangeError(`${label}: coordinates must be finite numbers, got (${x}, ${y})`);
  }
}

function assertLonLat(lon, lat, label) {
  assertFinitePair(lon, lat, label);
  if (lon < -360 || lon > 360 || lat < -90 || lat > 90) {
    throw new RangeError(`${label}: geographic coordinates out of range (${lon}, ${lat})`);
  }
}

function normalizeLongitude(lon) {
  if (lon >= -180 && lon <= 180) return lon;
  let wrapped = lon;
  while (wrapped > 180) wrapped -= 360;
  while (wrapped < -180) wrapped += 360;
  return wrapped;
}

function nad83ToEpsg2249(lonDeg, latDeg) {
  if (latDeg <= -89.999999) {
    throw new RangeError(`wgs84ToEpsg2249: latitude near South Pole LCC singularity (${latDeg})`);
  }
  const phi = latDeg * DEG_TO_RAD;
  const lam = lonDeg * DEG_TO_RAD;
  const rho = A_GRS80 * LCC_F * Math.pow(lccT(phi), LCC_N);
  const theta = LCC_N * (lam - LON0_RAD);
  const xM = X0_2249_M + rho * Math.sin(theta);
  const yM = Y0_2249_M + LCC_RHO0 - rho * Math.cos(theta);
  const easting = xM * M_TO_US_SURVEY_FT;
  const northing = yM * M_TO_US_SURVEY_FT;
  if (!Number.isFinite(easting) || !Number.isFinite(northing)) {
    throw new RangeError(`wgs84ToEpsg2249: non-finite projected coordinates for (${lonDeg}, ${latDeg})`);
  }
  return [easting, northing];
}

function epsg2249ToNad83(eastingFtUS, northingFtUS) {
  const x = eastingFtUS * US_SURVEY_FT_TO_M - X0_2249_M;
  const y = LCC_RHO0 - (northingFtUS * US_SURVEY_FT_TO_M - Y0_2249_M);
  const rho = (LCC_N >= 0 ? 1 : -1) * Math.hypot(x, y);
  const theta = Math.atan2(x, y);
  const t = Math.pow(rho / (A_GRS80 * LCC_F), 1 / LCC_N);

  let phi = Math.PI / 2 - 2 * Math.atan(t);
  for (let iter = 0; iter < 15; iter += 1) {
    const eSin = E_GRS80 * Math.sin(phi);
    const nextPhi =
      Math.PI / 2 - 2 * Math.atan(t * Math.pow((1 - eSin) / (1 + eSin), E_GRS80 / 2));
    if (Math.abs(nextPhi - phi) < 1e-15) {
      phi = nextPhi;
      break;
    }
    phi = nextPhi;
  }
  const lam = theta / LCC_N + LON0_RAD;
  return [lam * RAD_TO_DEG, phi * RAD_TO_DEG];
}

/**
 * Convert WGS84 longitude/latitude (EPSG:4326) to Massachusetts State Plane
 * Mainland US Survey Feet (EPSG:2249) using the NOAA/NGS NEHPGN HARN grid.
 * @param {number} lon Longitude in decimal degrees.
 * @param {number} lat Latitude in decimal degrees.
 * @returns {[number, number]} [eastingFtUS, northingFtUS]
 */
export function wgs84ToEpsg2249(lon, lat) {
  assertLonLat(lon, lat, 'wgs84ToEpsg2249');
  const normLon = normalizeLongitude(lon);
  const [nadLon, nadLat] = wgs84ToNad83(normLon, lat);
  return nad83ToEpsg2249(nadLon, nadLat);
}

/**
 * Convert Massachusetts State Plane Mainland US Survey Feet (EPSG:2249) to
 * WGS84 longitude/latitude (EPSG:4326) using the NOAA/NGS NEHPGN HARN grid.
 * @param {number} eastingFtUS Easting in US survey feet.
 * @param {number} northingFtUS Northing in US survey feet.
 * @returns {[number, number]} [lonDeg, latDeg]
 */
export function epsg2249ToWgs84(eastingFtUS, northingFtUS) {
  assertFinitePair(eastingFtUS, northingFtUS, 'epsg2249ToWgs84');
  const [nadLon, nadLat] = epsg2249ToNad83(eastingFtUS, northingFtUS);
  return nad83ToWgs84(nadLon, nadLat);
}

/**
 * Convert WGS84 longitude/latitude (EPSG:4326) to Spherical Web Mercator
 * meters (EPSG:3857). Polar latitudes beyond +/-85.0511287798066 deg clamp
 * cleanly to finite Mercator bounds.
 * @param {number} lon Longitude in decimal degrees.
 * @param {number} lat Latitude in decimal degrees.
 * @returns {[number, number]} [xMeters, yMeters]
 */
export function wgs84ToWebMercator(lon, lat) {
  assertLonLat(lon, lat, 'wgs84ToWebMercator');
  const normLon = normalizeLongitude(lon);
  const clampedLat = Math.max(-MAX_WEB_MERCATOR_LAT, Math.min(MAX_WEB_MERCATOR_LAT, lat));
  const x = R_MERC * normLon * DEG_TO_RAD;
  const y = R_MERC * Math.log(Math.tan(Math.PI / 4 + (clampedLat * DEG_TO_RAD) / 2));
  return [x, y];
}

/**
 * Convert Spherical Web Mercator meters (EPSG:3857) to WGS84 (EPSG:4326).
 * @param {number} xMeters Easting in meters.
 * @param {number} yMeters Northing in meters.
 * @returns {[number, number]} [lonDeg, latDeg]
 */
export function webMercatorToWgs84(xMeters, yMeters) {
  assertFinitePair(xMeters, yMeters, 'webMercatorToWgs84');
  const lon = (xMeters / R_MERC) * RAD_TO_DEG;
  const lat = (2 * Math.atan(Math.exp(yMeters / R_MERC)) - Math.PI / 2) * RAD_TO_DEG;
  return [lon, lat];
}

/**
 * Convert Massachusetts State Plane Mainland meters (EPSG:26986) to US Survey
 * Feet (EPSG:2249), accounting for the exact 0.0001016 m false-easting delta.
 */
export function epsg26986ToEpsg2249(eastingM, northingM) {
  assertFinitePair(eastingM, northingM, 'epsg26986ToEpsg2249');
  return [
    (eastingM + (X0_2249_M - X0_26986_M)) * M_TO_US_SURVEY_FT,
    northingM * M_TO_US_SURVEY_FT,
  ];
}

/**
 * Convert Massachusetts State Plane Mainland US Survey Feet (EPSG:2249) to
 * meters (EPSG:26986).
 */
export function epsg2249ToEpsg26986(eastingFtUS, northingFtUS) {
  assertFinitePair(eastingFtUS, northingFtUS, 'epsg2249ToEpsg26986');
  return [
    eastingFtUS * US_SURVEY_FT_TO_M - (X0_2249_M - X0_26986_M),
    northingFtUS * US_SURVEY_FT_TO_M,
  ];
}

/**
 * Convert EPSG:2249 (ftUS) to MacMillan Town World (X east, Z south) in ftUS.
 */
export function epsg2249ToTownWorld(eastingFtUS, northingFtUS) {
  assertFinitePair(eastingFtUS, northingFtUS, 'epsg2249ToTownWorld');
  return [eastingFtUS - MACMILLAN_E0, -(northingFtUS - MACMILLAN_N0)];
}

/**
 * Convert MacMillan Town World (X east, Z south) in ftUS to EPSG:2249 (ftUS).
 */
export function townWorldToEpsg2249(xFt, zFt) {
  assertFinitePair(xFt, zFt, 'townWorldToEpsg2249');
  return [MACMILLAN_E0 + xFt, MACMILLAN_N0 - zFt];
}

/**
 * Convert MacMillan Town World (X, Z) in ftUS to MacMillan Pier Local (xp, zp).
 */
export function townWorldToPierLocal(xFt, zFt) {
  assertFinitePair(xFt, zFt, 'townWorldToPierLocal');
  const xp = -xFt * MACMILLAN_COS_AZ - zFt * MACMILLAN_SIN_AZ;
  const zp = MACMILLAN_S0 + xFt * MACMILLAN_SIN_AZ - zFt * MACMILLAN_COS_AZ;
  return [xp, zp];
}

/**
 * Convert MacMillan Pier Local (xp, zp) in ftUS to MacMillan Town World (X, Z).
 */
export function pierLocalToTownWorld(xpFt, zpFt) {
  assertFinitePair(xpFt, zpFt, 'pierLocalToTownWorld');
  const ds = zpFt - MACMILLAN_S0;
  const x = -xpFt * MACMILLAN_COS_AZ + ds * MACMILLAN_SIN_AZ;
  const z = -xpFt * MACMILLAN_SIN_AZ - ds * MACMILLAN_COS_AZ;
  return [x, z];
}

function normalizeCrs(crs) {
  if (typeof crs !== 'string') {
    throw new TypeError(`CRS identifier must be a string, got ${typeof crs}`);
  }
  const upper = crs.trim().toUpperCase();
  if (upper === 'WGS84' || upper === 'CRS:84' || upper === 'OGC:CRS84') return 'EPSG:4326';
  if (upper === 'WEB_MERCATOR' || upper === 'WEBMERCATOR') return 'EPSG:3857';
  return upper;
}

const SUPPORTED_CRS = new Set(['EPSG:4326', 'EPSG:3857', 'EPSG:2249', 'EPSG:26986']);

/**
 * Transform a 2D coordinate pair between EPSG:4326, EPSG:3857, EPSG:2249, and EPSG:26986.
 * @param {string} fromCrs Source CRS identifier.
 * @param {string} toCrs Target CRS identifier.
 * @param {[number, number]} coord Coordinate pair [x, y].
 * @returns {[number, number]}
 */
export function transform(fromCrs, toCrs, coord) {
  const src = normalizeCrs(fromCrs);
  const dst = normalizeCrs(toCrs);
  if (!SUPPORTED_CRS.has(src)) {
    throw new RangeError(`Unsupported source CRS: ${fromCrs}`);
  }
  if (!SUPPORTED_CRS.has(dst)) {
    throw new RangeError(`Unsupported target CRS: ${toCrs}`);
  }
  if (!Array.isArray(coord) || coord.length < 2) {
    throw new TypeError('transform: coord must be a [x, y] numeric array');
  }
  const [x, y] = coord;
  assertFinitePair(x, y, `transform(${src} -> ${dst})`);

  if (src === dst) {
    if (src === 'EPSG:4326') assertLonLat(x, y, 'transform');
    return [x, y];
  }
  if (src === 'EPSG:26986' && dst === 'EPSG:2249') return epsg26986ToEpsg2249(x, y);
  if (src === 'EPSG:2249' && dst === 'EPSG:26986') return epsg2249ToEpsg26986(x, y);

  let lon;
  let lat;
  if (src === 'EPSG:4326') {
    assertLonLat(x, y, 'transform');
    [lon, lat] = [x, y];
  } else if (src === 'EPSG:3857') {
    [lon, lat] = webMercatorToWgs84(x, y);
  } else if (src === 'EPSG:2249') {
    [lon, lat] = epsg2249ToWgs84(x, y);
  } else {
    const [eFt, nFt] = epsg26986ToEpsg2249(x, y);
    [lon, lat] = epsg2249ToWgs84(eFt, nFt);
  }

  if (dst === 'EPSG:4326') return [lon, lat];
  if (dst === 'EPSG:3857') return wgs84ToWebMercator(lon, lat);
  if (dst === 'EPSG:2249') return wgs84ToEpsg2249(lon, lat);
  const [eFt, nFt] = wgs84ToEpsg2249(lon, lat);
  return epsg2249ToEpsg26986(eFt, nFt);
}

// Public aliases for ergonomic consumer & contract compatibility.
export const lonLatToEpsg2249 = wgs84ToEpsg2249;
export const epsg4326To2249 = wgs84ToEpsg2249;
export const epsg2249ToLonLat = epsg2249ToWgs84;
export const epsg2249To4326 = epsg2249ToWgs84;
export const wgs84ToEpsg3857 = wgs84ToWebMercator;
export const epsg4326To3857 = wgs84ToWebMercator;
export const epsg3857ToWgs84 = webMercatorToWgs84;
export const epsg3857To4326 = webMercatorToWgs84;

export const CRS_CONSTANTS = Object.freeze({
  usSurveyFootToMeters: US_SURVEY_FT_TO_M,
  metersToUsSurveyFoot: M_TO_US_SURVEY_FT,
  maxWebMercatorLat: MAX_WEB_MERCATOR_LAT,
  macmillanOriginEpsg2249: Object.freeze([MACMILLAN_E0, MACMILLAN_N0]),
  macmillanPierStationOffsetFt: MACMILLAN_S0,
  macmillanPierAzimuthDeg: MACMILLAN_AZ_DEG,
  harnGrid: Object.freeze({
    name: 'us_noaa_nehpgn.tif',
    sha256: 'e243921d524576f4fd2826eb25da4cda278acb62702ff5e8115620661961af6d',
    band0Sha256: 'ba7c2014153122a06caa099f0a6347c5446b6b72364ae8abcc0e843331825b39',
    band1Sha256: '0c40b1ff3531c68fa59a9c80116d9eaafee52a869faf61ea16193eefc2ea1a03',
    bounds: Object.freeze([NEHPGN_LON_MIN, NEHPGN_LAT_MIN, NEHPGN_LON_MAX, NEHPGN_LAT_MAX]),
    cols: NEHPGN_COLS,
    rows: NEHPGN_ROWS,
    stepDeg: NEHPGN_STEP_DEG,
  }),
});
