"""IPv4-only, offline VPC model. No packets, sockets, AWS API or real IP allocation."""
import ipaddress
import re
import sqlite3
import uuid
from .incident_guard import protect_active_fixture
from .database import connect
from .s3 import now, REGIONS

from .network_actions import WRITE_ACTIONS

class NetworkError(ValueError):
    pass

def _id(prefix):
    return prefix + "-" + uuid.uuid4().hex[:17]

def _name(value):
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_. -]{0,79}", value or "") or value != value.strip():
        raise NetworkError("Enter a name of 1–80 letters, digits, spaces, dots, underscores or hyphens.")
    return value

def _cidr(value, restricted=False):
    try:
        net = ipaddress.IPv4Network(value, strict=True)
    except (ValueError, TypeError):
        raise NetworkError("Enter a valid IPv4 CIDR with its network address, e.g. 10.0.1.0/24.") from None
    if restricted and not 16 <= net.prefixlen <= 28:
        raise NetworkError("VPC and subnet CIDR sizes must be /16 through /28 in this lab.")
    return net

def _ip(value):
    try:
        return ipaddress.IPv4Address(value)
    except (ValueError, TypeError):
        raise NetworkError("Enter a valid IPv4 address.") from None

def _port(value):
    try:
        port = int(value)
    except (ValueError, TypeError):
        raise NetworkError("Enter an integer port from 1 through 65535.") from None
    if not 1 <= port <= 65535:
        raise NetworkError("Port must be 1 through 65535.")
    return port

def _get(conn, table, key):
    # Table names are constants selected only by internal callers.
    row = conn.execute(f"SELECT * FROM {table} WHERE id=?", (key,)).fetchone()
    if row is None:
        raise NetworkError("Selected resource was not found in this environment.")
    return dict(row)

def _event(conn, message, severity="info", iid=None):
    conn.execute("INSERT INTO events(resource_id,severity,message,created_at) VALUES (?,?,?,?)",
                 (iid, severity, "VPC · " + message, now()))

def setup_networking(path, corporate=False):
    with connect(path) as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS net_vpcs (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL, cidr TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS net_gateways (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, region TEXT NOT NULL,
          vpc_id TEXT UNIQUE REFERENCES net_vpcs(id)
        );
        CREATE TABLE IF NOT EXISTS net_tables (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, vpc_id TEXT NOT NULL REFERENCES net_vpcs(id),
          gateway_id TEXT REFERENCES net_gateways(id), is_main INTEGER NOT NULL DEFAULT 0
        );
        CREATE UNIQUE INDEX IF NOT EXISTS net_main ON net_tables(vpc_id) WHERE is_main=1;
        CREATE TABLE IF NOT EXISTS net_subnets (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, vpc_id TEXT NOT NULL REFERENCES net_vpcs(id),
          cidr TEXT NOT NULL, table_id TEXT NOT NULL REFERENCES net_tables(id)
        );
        CREATE TABLE IF NOT EXISTS net_groups (
          id TEXT PRIMARY KEY, name TEXT NOT NULL, vpc_id TEXT NOT NULL REFERENCES net_vpcs(id)
        );
        CREATE TABLE IF NOT EXISTS net_rules (
          id TEXT PRIMARY KEY, group_id TEXT NOT NULL REFERENCES net_groups(id) ON DELETE CASCADE,
          direction TEXT NOT NULL CHECK(direction IN ('inbound','outbound')),
          protocol TEXT NOT NULL CHECK(protocol IN ('tcp','udp','all')),
          first_port INTEGER NOT NULL, last_port INTEGER NOT NULL, cidr TEXT NOT NULL,
          UNIQUE(group_id,direction,protocol,first_port,last_port,cidr)
        );
        CREATE TABLE IF NOT EXISTS net_assignments (
          instance_id TEXT PRIMARY KEY REFERENCES ec2_instances(id),
          subnet_id TEXT NOT NULL REFERENCES net_subnets(id),
          group_id TEXT NOT NULL REFERENCES net_groups(id), private_ip TEXT NOT NULL, public_ip TEXT UNIQUE,
          UNIQUE(subnet_id,private_ip)
        );
        CREATE TRIGGER IF NOT EXISTS net_release_terminated AFTER UPDATE OF state ON ec2_instances
          WHEN NEW.state='terminated' BEGIN DELETE FROM net_assignments WHERE instance_id=NEW.id; END;
        """)
        if not corporate:
            return
        conn.execute("BEGIN IMMEDIATE")
        if not conn.execute("INSERT OR IGNORE INTO lab_metadata VALUES ('corporate_network_seed_v1')").rowcount:
            return
        conn.execute("INSERT INTO net_vpcs VALUES ('vpc-northstar','northstar-vpc','us-west-2','10.0.0.0/16')")
        conn.execute("INSERT INTO net_gateways VALUES ('igw-northstar','northstar-internet-gateway','us-west-2','vpc-northstar')")
        conn.executemany("INSERT INTO net_tables VALUES (?,?,?,?,?)", [
            ("rtb-northstar-private","northstar-private-route-table","vpc-northstar",None,1),
            ("rtb-northstar-public","northstar-public-route-table","vpc-northstar","igw-northstar",0)])
        conn.executemany("INSERT INTO net_subnets VALUES (?,?,?,?,?)", [
            ("subnet-northstar-public","northstar-public-subnet","vpc-northstar","10.0.1.0/24","rtb-northstar-public"),
            ("subnet-northstar-private","northstar-private-subnet","vpc-northstar","10.0.2.0/24","rtb-northstar-private")])
        conn.executemany("INSERT INTO net_groups VALUES (?,?,?)", [
            ("sg-northstar-web","northstar-web-sg","vpc-northstar"),("sg-northstar-app","northstar-app-sg","vpc-northstar")])
        # Seed HTTPS incident: HTTP is allowed, HTTPS is missing. Private app only accepts TCP 8080 from web subnet.
        conn.executemany("INSERT INTO net_rules VALUES (?,?,?,?,?,?,?)", [
            ("sgr-web-http","sg-northstar-web","inbound","tcp",80,80,"0.0.0.0/0"),
            ("sgr-web-out","sg-northstar-web","outbound","all",0,65535,"0.0.0.0/0"),
            ("sgr-app-in","sg-northstar-app","inbound","tcp",8080,8080,"10.0.1.0/24"),
            ("sgr-app-out","sg-northstar-app","outbound","all",0,65535,"0.0.0.0/0")])
        for iid, subnet, group, private, public in [
            ("i-00000000000000001","subnet-northstar-public","sg-northstar-web","10.0.1.4","203.0.113.10"),
            ("i-00000000000000002","subnet-northstar-private","sg-northstar-app","10.0.2.4",None),
            ("i-00000000000000003","subnet-northstar-private","sg-northstar-app","10.0.2.5",None)]:
            if conn.execute("SELECT 1 FROM ec2_instances WHERE id=? AND state!='terminated'", (iid,)).fetchone():
                conn.execute("INSERT INTO net_assignments VALUES (?,?,?,?,?)",(iid,subnet,group,private,public))

class Network:
    def __init__(self, path):
        self.path = path

    def inventory(self):
        with connect(self.path) as conn:
            conn.execute("BEGIN")
            result = {k: [dict(r) for r in conn.execute(f"SELECT * FROM {table} ORDER BY name,id")]
                      for k,table in (("vpcs","net_vpcs"),("subnets","net_subnets"),("groups","net_groups"),
                                      ("tables","net_tables"),("gateways","net_gateways"))}
            result["rules"] = [dict(r) for r in conn.execute("SELECT * FROM net_rules ORDER BY direction,protocol,first_port,id")]
            result["instances"] = [dict(r) for r in conn.execute("""SELECT r.id,r.name,r.region,e.state,a.subnet_id,a.group_id,a.private_ip,a.public_ip,
                  s.name AS subnet_name,g.name AS group_name,v.name AS vpc_name FROM ec2_instances e JOIN resources r ON r.id=e.id
                  LEFT JOIN net_assignments a ON a.instance_id=e.id LEFT JOIN net_subnets s ON s.id=a.subnet_id
                  LEFT JOIN net_groups g ON g.id=a.group_id LEFT JOIN net_vpcs v ON v.id=s.vpc_id ORDER BY r.name,r.id""")]
            tables = {t["id"]: t for t in result["tables"]}
            names = {v["id"]: v["name"] for v in result["vpcs"]}
            for s in result["subnets"]:
                t = tables[s["table_id"]]
                s.update(vpc_name=names[s["vpc_id"]], table_name=t["name"], kind="Public" if t["gateway_id"] else "Private")
            for g in result["groups"]:
                g["vpc_name"] = names[g["vpc_id"]]
                g["rules"] = [r for r in result["rules"] if r["group_id"] == g["id"]]
            for t in result["tables"]:
                t["vpc_name"] = names[t["vpc_id"]]
                t["local_cidr"] = next(v["cidr"] for v in result["vpcs"] if v["id"]==t["vpc_id"])
            for g in result["gateways"]:
                g["vpc_name"] = names.get(g["vpc_id"])
            return result

    def assignment(self, iid):
        with connect(self.path) as conn:
            row = conn.execute("""SELECT a.*,s.name AS subnet_name,g.name AS group_name,v.name AS vpc_name
              FROM net_assignments a JOIN net_subnets s ON s.id=a.subnet_id JOIN net_groups g ON g.id=a.group_id
              JOIN net_vpcs v ON v.id=s.vpc_id WHERE a.instance_id=?""",(iid,)).fetchone()
            return dict(row) if row else None

    def mutate(self, op, form):
        if op not in WRITE_ACTIONS:
            raise NetworkError("Unknown networking operation.")
        try:
            with connect(self.path) as c:
                c.execute("BEGIN IMMEDIATE")
                message = self._mutate(c, op, form)
                _event(c,message)
                return message
        except sqlite3.IntegrityError as exc:
            raise NetworkError("Resource is in use, already exists, or conflicts with another resource. Remove dependencies first.") from exc

    def _mutate(self,c,op,f):
        if op == "create_vpc":
            name, region, net = _name(f.get("name")), f.get("region"), _cidr(f.get("cidr"),True)
            if region not in REGIONS:
                raise NetworkError("Choose a supported region.")
            if not any(net.subnet_of(ipaddress.IPv4Network(n)) for n in ("10.0.0.0/8","172.16.0.0/12","192.168.0.0/16")):
                raise NetworkError("Select an RFC 1918 private IPv4 block for this lab.")
            vid = _id("vpc")
            c.execute("INSERT INTO net_vpcs VALUES (?,?,?,?)",(vid,name,region,str(net)))
            c.execute("INSERT INTO net_tables VALUES (?,?,?,NULL,1)",(_id("rtb"),name+"-main",vid))
            return f"{name}: VPC created (main route table included)"
        if op == "create_subnet":
            v = _get(c,"net_vpcs",f.get("vpc")); name = _name(f.get("name")); net = _cidr(f.get("cidr"),True)
            if not net.subnet_of(_cidr(v["cidr"])):
                raise NetworkError("Subnet CIDR must be inside its VPC CIDR.")
            if any(net.overlaps(_cidr(r["cidr"])) for r in c.execute("SELECT cidr FROM net_subnets WHERE vpc_id=?",(v["id"],))):
                raise NetworkError("Subnet CIDR overlaps an existing subnet in this VPC.")
            tid = c.execute("SELECT id FROM net_tables WHERE vpc_id=? AND is_main=1",(v["id"],)).fetchone()["id"]
            c.execute("INSERT INTO net_subnets VALUES (?,?,?,?,?)",(_id("subnet"),name,v["id"],str(net),tid))
            return f"{name}: subnet created"
        if op in ("create_group","create_table"):
            v = _get(c,"net_vpcs",f.get("vpc")); name = _name(f.get("name"))
            if op == "create_group":
                gid = _id("sg")
                c.execute("INSERT INTO net_groups VALUES (?,?,?)",(gid,name,v["id"]))
                c.execute("INSERT INTO net_rules VALUES (?,?,?,?,?,?,?)",(_id("sgr"),gid,"outbound","all",0,65535,"0.0.0.0/0"))
                return f"{name}: security group created"
            c.execute("INSERT INTO net_tables VALUES (?,?,?,NULL,0)",(_id("rtb"),name,v["id"]))
            return f"{name}: route table created"
        if op in ("add_ingress","add_egress"):
            group = _get(c,"net_groups",f.get("group")); direction = "inbound" if op=="add_ingress" else "outbound"
            proto = f.get("protocol"); net = _cidr(f.get("cidr"))
            if proto not in ("tcp","udp","all"):
                raise NetworkError("Choose TCP, UDP or All traffic.")
            lo, hi = (0,65535) if proto=="all" else (_port(f.get("first_port")),_port(f.get("last_port")))
            if lo>hi:
                raise NetworkError("Start port cannot exceed end port.")
            c.execute("INSERT INTO net_rules VALUES (?,?,?,?,?,?,?)",(_id("sgr"),group["id"],direction,proto,lo,hi,str(net)))
            return f"{group['name']}: {direction} rule added ({proto} {lo}-{hi}, {net})"
        if op in ("remove_ingress","remove_egress"):
            r = _get(c,"net_rules",f.get("rule")); direction = "inbound" if op=="remove_ingress" else "outbound"
            if r["direction"] != direction:
                raise NetworkError("Rule direction does not match the operation.")
            group = _get(c,"net_groups",r["group_id"])
            c.execute("DELETE FROM net_rules WHERE id=?",(r["id"],))
            return f"{group['name']}: {direction} rule removed"
        if op == "create_gateway":
            name, region = _name(f.get("name")),f.get("region")
            if region not in REGIONS: raise NetworkError("Choose a valid region.")
            c.execute("INSERT INTO net_gateways VALUES (?,?,?,NULL)",(_id("igw"),name,region))
            return f"{name}: internet gateway created"
        if op in ("attach_gateway","detach_gateway"):
            g = _get(c,"net_gateways",f.get("gateway"))
            if op=="attach_gateway":
                v = _get(c,"net_vpcs",f.get("vpc"))
                if g["vpc_id"] or g["region"]!=v["region"]:
                    raise NetworkError("Gateway must be unattached and in the same region as the VPC.")
                c.execute("UPDATE net_gateways SET vpc_id=? WHERE id=?",(v["id"],g["id"]))
            else:
                if not g["vpc_id"]: raise NetworkError("Gateway is not attached.")
                if c.execute("SELECT 1 FROM net_tables WHERE gateway_id=?",(g["id"],)).fetchone():
                    raise NetworkError("Remove default routes targeting this gateway before detaching.")
                c.execute("UPDATE net_gateways SET vpc_id=NULL WHERE id=?",(g["id"],))
            return f"{g['name']}: internet gateway {'attached' if op=='attach_gateway' else 'detached'}"
        if op in ("add_route","remove_route"):
            t = _get(c,"net_tables",f.get("table"))
            if op=="add_route":
                g = _get(c,"net_gateways",f.get("gateway"))
                if g["vpc_id"]!=t["vpc_id"]: raise NetworkError("Gateway must be attached to this route table's VPC.")
                if t["gateway_id"]: raise NetworkError("A default route already exists; remove it before replacing.")
                c.execute("UPDATE net_tables SET gateway_id=? WHERE id=?",(g["id"],t["id"]))
            else:
                if not t["gateway_id"]: raise NetworkError("No default internet route exists.")
                c.execute("UPDATE net_tables SET gateway_id=NULL WHERE id=?",(t["id"],))
            return f"{t['name']}: default route 0.0.0.0/0 {'added' if op=='add_route' else 'removed'}"
        if op=="associate_table":
            s = _get(c,"net_subnets",f.get("subnet")); t = _get(c,"net_tables",f.get("table"))
            if s["vpc_id"]!=t["vpc_id"]: raise NetworkError("Subnet and route table must belong to the same VPC.")
            c.execute("UPDATE net_subnets SET table_id=? WHERE id=?",(t["id"],s["id"]))
            return f"{s['name']}: associated with {t['name']}"
        if op in ("assign_instance","unassign_instance"):
            vm = self._instance(c,f.get("instance"))
            if vm["state"]=="terminated": raise NetworkError("Terminated instances cannot be assigned a network.")
            if op=="unassign_instance":
                if not c.execute("DELETE FROM net_assignments WHERE instance_id=?",(vm["id"],)).rowcount:
                    raise NetworkError("Instance has no network assignment.")
                return f"{vm['name']}: simulated network assignment removed"
            s = _get(c,"net_subnets",f.get("subnet")); g = _get(c,"net_groups",f.get("group")); v = _get(c,"net_vpcs",s["vpc_id"])
            if s["vpc_id"]!=g["vpc_id"] or vm["region"]!=v["region"]:
                raise NetworkError("Instance, subnet and security group must share the region and the subnet/group must share the VPC.")
            old = c.execute("SELECT * FROM net_assignments WHERE instance_id=?",(vm["id"],)).fetchone()
            net = _cidr(s["cidr"])
            used = {r["private_ip"] for r in c.execute("SELECT private_ip FROM net_assignments WHERE subnet_id=? AND instance_id!=?",(s["id"],vm["id"]))}
            private = old["private_ip"] if old and old["subnet_id"]==s["id"] else next((str(net[i]) for i in range(4,net.num_addresses-1) if str(net[i]) not in used),None)
            if private is None: raise NetworkError("Subnet has no available simulated private IP addresses.")
            public = None
            if f.get("public_ip")=="on":
                used = {r["public_ip"] for r in c.execute("SELECT public_ip FROM net_assignments WHERE instance_id!=?",(vm["id"],))}
                public = old["public_ip"] if old and old["public_ip"] else next((f"203.0.113.{i}" for i in range(1,255) if f"203.0.113.{i}" not in used),None)
                if public is None: raise NetworkError("Simulated public IP pool exhausted.")
            c.execute("INSERT INTO net_assignments VALUES (?,?,?,?,?) ON CONFLICT(instance_id) DO UPDATE SET subnet_id=excluded.subnet_id,group_id=excluded.group_id,private_ip=excluded.private_ip,public_ip=excluded.public_ip",(vm["id"],s["id"],g["id"],private,public))
            return f"{vm['name']}: simulated network assignment saved"
        if op.startswith("delete_"):
            table = {"delete_vpc":"net_vpcs","delete_subnet":"net_subnets","delete_group":"net_groups","delete_table":"net_tables","delete_gateway":"net_gateways"}[op]
            r = _get(c,table,f.get("id"))
            if f.get("confirm")!="yes": raise NetworkError("Confirm deletion first.")
            protected = {"delete_vpc":"VPC", "delete_subnet":"Subnet", "delete_group":"SecurityGroup",
                         "delete_table":"RouteTable", "delete_gateway":"InternetGateway"}[op]
            protect_active_fixture(c, protected, r["id"], NetworkError)
            if op=="delete_table" and r["is_main"]: raise NetworkError("The main route table is removed only with its VPC.")
            if op=="delete_gateway" and r["vpc_id"]: raise NetworkError("Detach the gateway first.")
            if op=="delete_vpc":
                c.execute("DELETE FROM net_tables WHERE vpc_id=? AND is_main=1",(r["id"],))
            c.execute(f"DELETE FROM {table} WHERE id=?",(r["id"],))
            return f"{r['name']}: resource deleted"
        raise NetworkError("Unknown networking operation.")

    @staticmethod
    def _instance(c,iid):
        row=c.execute("""SELECT r.id,r.name,r.region,e.state,a.subnet_id,a.group_id,a.private_ip,a.public_ip,s.vpc_id,t.gateway_id
          FROM resources r JOIN ec2_instances e ON e.id=r.id LEFT JOIN net_assignments a ON a.instance_id=r.id
          LEFT JOIN net_subnets s ON s.id=a.subnet_id LEFT JOIN net_tables t ON t.id=s.table_id WHERE r.id=?""",(iid,)).fetchone()
        if not row: raise NetworkError("Instance not found in this environment.")
        return dict(row)

    @staticmethod
    def _allows(c,group,direction,proto,port,peer):
        return any((r["protocol"]=="all" or r["protocol"]==proto) and r["first_port"]<=port<=r["last_port"]
                   and peer in _cidr(r["cidr"]) for r in c.execute("SELECT * FROM net_rules WHERE group_id=? AND direction=?",(group,direction)))

    def probe(self,source,destination,protocol,port,internet_ip="198.51.100.10",actor="lab-admin"):
        with connect(self.path) as c:
            c.execute("BEGIN IMMEDIATE")
            result = self.evaluate_probe(c, source, destination, protocol, port, internet_ip)
            _event(c, f"Connectivity {result['label']} {protocol.upper()} {result['port']} ({actor}): "
                   f"{'ALLOWED' if result['allowed'] else 'BLOCKED'}", "info" if result["allowed"] else "warning")
            return result

    def evaluate_probe(self, c, source, destination, protocol, port, internet_ip="198.51.100.10"):
        """Pure evaluation on the caller's SQLite snapshot; never logs or writes."""
        if protocol not in ("tcp","udp"): raise NetworkError("Choose TCP or UDP.")
        port = _port(port)
        if source=="internet" and destination=="internet": raise NetworkError("Choose at least one EC2 instance.")
        if source==destination: raise NetworkError("Choose two different endpoints.")
        src = None if source=="internet" else self._instance(c,source)
        dst = None if destination=="internet" else self._instance(c,destination)
        outside = _ip(internet_ip) if not src or not dst else None
        checks=[]
        def check(label,passed,detail):
            checks.append({"label":label,"passed":bool(passed),"detail":detail})
            return passed
        for vm in (src,dst):
            if vm:
                check(vm["name"]+" state",vm["state"]=="running",vm["state"])
                check(vm["name"]+" networking",bool(vm["subnet_id"]),"Network assignment present" if vm["subnet_id"] else "No network assignment")
        if all(x["passed"] for x in checks):
            if src and dst:
                same = src["vpc_id"]==dst["vpc_id"]
                check("VPC local route",same,"Same VPC; implicit local route" if same else "Different VPCs; peering is not modeled")
                if same:
                    check("Source outbound security group",self._allows(c,src["group_id"],"outbound",protocol,port,_ip(dst["private_ip"])),"Destination "+dst["private_ip"])
                    check("Destination inbound security group",self._allows(c,dst["group_id"],"inbound",protocol,port,_ip(src["private_ip"])),"Source "+src["private_ip"])
            else:
                vm = src or dst
                check("Default internet route",bool(vm["gateway_id"]),"0.0.0.0/0 via attached internet gateway" if vm["gateway_id"] else "No default internet gateway route")
                check("Simulated public IPv4",bool(vm["public_ip"]),vm["public_ip"] or "No public IPv4 address")
                direction = "outbound" if src else "inbound"
                check(direction.title()+" security group",self._allows(c,vm["group_id"],direction,protocol,port,outside),f"Peer {outside}")
        allowed = all(x["passed"] for x in checks)
        label = (src["name"] if src else "Internet")+" → "+(dst["name"] if dst else "Internet")
        return {"allowed":allowed,"label":label,"protocol":protocol,"port":port,"checks":checks}
